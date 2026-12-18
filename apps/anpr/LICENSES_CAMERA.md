# Camera & Stream Dependency Licenses

| Component | Version | License | Notes |
| :--- | :--- | :--- | :--- |
| `opencv-python-headless` | `5.1.0.95` | **Apache-2.0** | Bundled FFmpeg decode binaries are **LGPL-2.1+** |
| `av` (PyAV) | `19.1.0` | **BSD-3-Clause** | Bundled `libavutil 61`, `libavcodec 63`, `libavformat 63` are **LGPL-2.1+** |
| `anpr_core/onvif.py` | built-in | **Project License (MIT/Apache-2.0 clean)** | Pure-Python stdlib WS-Discovery & ONVIF SOAP (no `zeep`/`gpl` deps) |
| `anpr_core/camera_store.py` (`SecretStore`) | built-in | **Project License** | Pure-Python stdlib `hmac` + `hashlib.sha256` + `secrets` |
| `fast-alpr`, `onnxruntime`, `pydantic`, `pyyaml` | pinned in `requirements.txt` | **MIT** | |
