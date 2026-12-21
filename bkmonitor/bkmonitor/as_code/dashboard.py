"""Grafana 导入路径相对于 grafana/，只支持根目录和一层文件夹。"""


def split_dashboard_path(path: str) -> tuple[str, str]:
    parts = path.split("/")
    if len(parts) > 2 or "\\" in path or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Expected a file or a single folder and file under grafana/.")
    return (parts[0], parts[1]) if len(parts) == 2 else ("", parts[0])
