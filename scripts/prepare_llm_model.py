"""Download the small CPU model before starting the web server."""

from pathlib import Path

from huggingface_hub import snapshot_download


MODEL_ID = "Qwen/Qwen2.5-1.5B-Instruct"
ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "models" / "hf" / MODEL_ID.replace("/", "__")


def main():
    target = snapshot_download(
        repo_id=MODEL_ID,
        local_dir=str(TARGET),
        cache_dir=str(ROOT / "models" / ".cache" / "huggingface"),
        allow_patterns=["*.json", "*.safetensors", "*.txt", "*.model", "*.jinja"],
        max_workers=2,
    )
    print(f"LLM prepared: {target}", flush=True)


if __name__ == "__main__":
    main()
