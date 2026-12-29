from __future__ import annotations

from pathlib import Path

from prefect import flow, task

from scripts.train_ocr_quality import train


@task(retries=2, retry_delay_seconds=30)
def ingest_and_train(output_dir: str, max_samples: int) -> dict[str, float]:
    return train(Path(output_dir), max_samples)


@flow(name="invoiceflow-ocr-quality")
def invoiceflow_ocr_quality_flow(output_dir: str = "data", max_samples: int = 712) -> dict[str, float]:
    return ingest_and_train(output_dir, max_samples)


if __name__ == "__main__":
    print(invoiceflow_ocr_quality_flow())
