from dataclasses import dataclass


@dataclass(slots=True)
class FranzConfig:
    vlm_endpoint_url: str = "http://127.0.0.1:1235/v1/chat/completions"
    vlm_model_name: str = "qwen3-vl-2b"
    vlm_temperature: float = 0.4
    vlm_top_p: float = 0.9
    vlm_max_tokens: int = 300
    server_host: str = "127.0.0.1"
    server_port: int = 1234
    capture_region: str = ""
    capture_width: int = 640
    capture_height: int = 640
    capture_delay_seconds: float = 2.5
    change_threshold: float = 0.005
    action_delay_seconds: float = 0.3
    show_cursor: bool = True


CONFIG: FranzConfig = FranzConfig()
