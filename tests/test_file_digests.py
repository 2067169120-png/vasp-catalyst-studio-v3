"""普通文件的 SHA-256 必须流式、可复用。科学快照继续自行做绑定检查。"""
from __future__ import annotations

import hashlib
import io

import pytest

from vcstudio.shared import digests, manifest


@pytest.mark.parametrize("content", [b"", b"\x00\xff\r\n", bytes(range(256)) * 8193],
                         ids=["empty", "binary", "multi-chunk"])
def test_streaming_digest_matches_bytes_without_unbounded_reads(content, monkeypatch):
    sizes = []

    class Stream(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            sizes.append(size)
            return super().read(size)

    monkeypatch.setattr(digests, "open", lambda *_: Stream(content), raising=False)
    assert digests.sha256_file("large-output") == hashlib.sha256(content).hexdigest()
    assert len(sizes) >= 1
    assert manifest.sha256_file is digests.sha256_file


def test_digest_reopens_file_and_does_not_hide_missing_evidence(tmp_path):
    path = tmp_path / "CONTCAR"
    path.write_bytes(b"old")
    original = digests.sha256_file(path)
    path.write_bytes(b"new")
    assert digests.sha256_file(str(path)) != original
    path.unlink()
    with pytest.raises(FileNotFoundError):
        digests.sha256_file(path)
