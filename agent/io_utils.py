"""文件写入工具：原子写，避免进程中断留下截断文件。"""
import json
import os
import tempfile


def write_text_atomic(path, text, encoding="utf-8"):
    """先写同目录临时文件再 os.replace，保证目标文件要么是旧内容要么是完整新内容。"""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path, obj, indent=2):
    """JSON 原子写入（ensure_ascii=False，UTF-8）。"""
    write_text_atomic(path, json.dumps(obj, ensure_ascii=False, indent=indent))
