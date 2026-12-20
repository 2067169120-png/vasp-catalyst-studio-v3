"""对大文件流式计算摘要，不把整个输出文件读入内存。"""
from __future__ import annotations

import hashlib
import os


def sha256_file(path: str | os.PathLike[str]) -> str:
    """读取当前字节。需要身份、大小与前后状态约束的调用继续使用各自的快照协议。"""
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()
