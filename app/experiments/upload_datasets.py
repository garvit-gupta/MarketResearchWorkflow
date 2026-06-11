"""
Upload local dataset JSON files to Phoenix Cloud.

Usage:
    uv run python -m app.experiments.upload_datasets
"""

import json
from pathlib import Path

import app  # loads .env / RUN_MODE
from app.instrumentation.phoenix_setup import get_phoenix_client


DATASETS_DIR = Path(__file__).resolve().parent.parent.parent / "datasets"

DATASET_FILES = {
    "dataset_llm_launch": DATASETS_DIR / "dataset_llm_launch.json",
    "dataset_physical_launch": DATASETS_DIR / "dataset_physical_launch.json",
    "dataset_edge_cases": DATASETS_DIR / "dataset_edge_cases.json",
}

DESCRIPTIONS = {
    "dataset_llm_launch": "Market research examples for LLM product launches (Gemma-Local, LexAI).",
    "dataset_physical_launch": "Market research examples for physical product launches (SmartFrame).",
    "dataset_edge_cases": "Edge-case examples: missing input, sparse evidence, time-sensitive data.",
}


def upload_dataset(client, name: str, path: Path) -> None:
    examples: list[dict] = json.loads(path.read_text())

    inputs = [ex["input"] for ex in examples]
    outputs = [ex.get("output") or {} for ex in examples]
    metadata = [ex.get("metadata") or {} for ex in examples]

    try:
        existing = client.datasets.get_dataset(dataset=name)
        print(f"  [{name}] already exists — adding {len(examples)} examples")
        client.datasets.add_examples_to_dataset(
            dataset=existing,
            inputs=inputs,
            outputs=outputs,
            metadata=metadata,
        )
    except Exception:
        print(f"  [{name}] creating new dataset with {len(examples)} examples")
        client.datasets.create_dataset(
            name=name,
            inputs=inputs,
            outputs=outputs,
            metadata=metadata,
            dataset_description=DESCRIPTIONS[name],
        )
    print(f"  [{name}] done")


def main() -> None:
    client = get_phoenix_client()
    print("Uploading datasets to Phoenix Cloud...\n")
    for name, path in DATASET_FILES.items():
        if not path.exists():
            print(f"  [{name}] file not found: {path} — skipping")
            continue
        upload_dataset(client, name, path)
    print("\nAll datasets uploaded.")


if __name__ == "__main__":
    main()
