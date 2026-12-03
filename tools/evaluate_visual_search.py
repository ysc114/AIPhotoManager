"""Run a read-only retrieval benchmark on an explicitly labeled local corpus."""

import argparse
import json
import math
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path
from time import perf_counter

import numpy as np

from core.visual_search.embedding import ClipImageEncoder
from core.visual_search.query import expand_queries


class EmbeddingGemmaEncoder:
    """Benchmark the official text and vision encoders from a local snapshot."""

    def __init__(self, directory, device):
        import torch
        from sentence_transformers import SentenceTransformer

        self.device = device
        self.dtype = (torch.bfloat16 if device == "cuda" and torch.cuda.is_bf16_supported()
                      else torch.float32)
        self.model = SentenceTransformer(
            str(directory.resolve()), device=device, local_files_only=True,
            config_kwargs={"audio_config": None}, model_kwargs={"dtype": self.dtype},
        )

    def encode_batch(self, paths, progress_cb=None):
        from PIL import Image

        vectors = []
        for start in range(0, len(paths), 4):
            batch = []
            for path in paths[start:start + 4]:
                with Image.open(path) as image:
                    batch.append({"image": image.convert("RGB")})
            vectors.extend(self.model.encode(batch, batch_size=4,
                                             normalize_embeddings=True, show_progress_bar=False))
            if progress_cb:
                progress_cb(len(vectors), len(paths))
        return vectors

    def encode_text(self, texts):
        return self.model.encode(texts, prompt_name="SearchQuery",
                                 normalize_embeddings=True, show_progress_bar=False)

    def model_info(self):
        return {"model_name": "EmbeddingGemma 2", "device": self.device,
                "dtype": str(self.dtype), "embedding_dimension": 768}


def evaluate(encoder, images, queries, k=5, on_progress=None):
    if not images or not queries or k < 1:
        raise ValueError("Expected images, queries and a positive k.")
    if len(set(images)) != len(images):
        raise ValueError("Image paths must be unique.")
    image_rows = {path: index for index, path in enumerate(images)}
    cases = []
    for query, relevant in queries:
        if not query.strip() or not relevant or not set(relevant) <= image_rows.keys():
            raise ValueError(f"Missing query or invalid relevant image in {query!r}.")
        cases.append((query, {image_rows[path] for path in relevant}))

    started = perf_counter()
    encoded = encoder.encode_batch(images, progress_cb=on_progress)
    if len(encoded) != len(images) or any(vector is None for vector in encoded):
        raise ValueError("Some benchmark images could not be encoded.")
    vectors = np.vstack(encoded)
    if not np.isfinite(vectors).all():
        raise ValueError("Invalid image embedding.")
    image_seconds = perf_counter() - started
    rows = []
    for query, relevant in cases:
        variants = expand_queries(query)
        started = perf_counter()
        text_vectors = np.asarray(encoder.encode_text(variants))
        if not np.isfinite(text_vectors).all():
            raise ValueError("Invalid text embedding.")
        scores = text_vectors @ vectors.T
        elapsed_ms = (perf_counter() - started) * 1000
        rows.append({
            "query": query, "variants": variants, "query_ms": round(elapsed_ms, 1),
            "original": _metrics(scores[0], relevant, k),
            "expanded": _metrics(scores.max(axis=0), relevant, k),
        })
    summary = {}
    for mode in ("original", "expanded"):
        summary[mode] = {key: round(float(np.mean([row[mode][key] for row in rows])), 4)
                         for key in ("recall", "ndcg")}
    summary["query_median_ms"] = round(float(np.median([row["query_ms"] for row in rows])), 1)
    return {"images": len(images), "queries": len(cases), "k": k,
            "image_seconds": round(image_seconds, 2), "summary": summary, "results": rows}


def _metrics(scores, relevant, k):
    top = np.argsort(-scores, kind="stable")[:k]
    matches = [i for i, row in enumerate(top) if row in relevant]
    ideal = sum(1 / math.log2(i + 2) for i in range(min(k, len(relevant))))
    return {"recall": len(matches) / len(relevant),
            "ndcg": sum(1 / math.log2(i + 2) for i in matches) / ideal}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--model")
    parser.add_argument("--pretrained")
    parser.add_argument("--gemma-dir", type=Path, help="Use a local EmbeddingGemma 2 snapshot.")
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    args = parser.parse_args()
    root = args.manifest.resolve().parent
    data = json.loads(args.manifest.read_text(encoding="utf-8"))
    paths = {name: str((root / name).resolve()) for name in data["images"]}
    queries = [(case["query"], [paths[name] for name in case["relevant"]])
               for case in data["queries"]]
    # Prevent downloads while using the developer's existing local weights.
    os.environ["HF_HUB_OFFLINE"] = "1"
    with redirect_stdout(sys.stderr):
        if args.device == "cuda":
            import torch
            if not torch.cuda.is_available():
                parser.error("CUDA is unavailable in the benchmark interpreter.")
            torch.cuda.reset_peak_memory_stats()
        started = perf_counter()
        encoder = (EmbeddingGemmaEncoder(args.gemma_dir, args.device) if args.gemma_dir
                   else ClipImageEncoder(args.model, args.pretrained, args.device))
        model = encoder.model_info()
        load_seconds = perf_counter() - started
        if model["device"] != args.device:
            parser.error("The model did not load on the selected device.")
        result = evaluate(encoder, list(paths.values()), queries, args.k)
        result["model"] = model
        result["load_seconds"] = round(load_seconds, 2)
        if args.device == "cuda":
            result["peak_allocated_mib"] = round(torch.cuda.max_memory_allocated() / 2**20, 1)
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
