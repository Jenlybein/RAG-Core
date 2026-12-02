"""文本类解析器的统一字节解码入口（#289）。

策略：
1. **严格 UTF-8 优先**：零额外开销直通，UTF-8 文件（含带 BOM 的 UTF-8）直接返回。
2. **仅在 UTF-8 失败时回退**：
   - 若带 UTF-16 BOM（``0xFF 0xFE`` / ``0xFE 0xFF``），尝试严格 UTF-16 解码；
   - 含 NUL 字节（``0x00``）的非 UTF-16 字节直接视为二进制损坏，抛出原始 ``UnicodeDecodeError``；
   - 使用已安装的 ``charset-normalizer`` 探测编码：
     - 若 ``best`` 存在且命中 GB 系列编码（``gb18030`` / ``gbk`` / ``gb2312`` / ``hz``）且混乱度低
       （``chaos < 0.2``），统一用超集 ``gb18030`` 严格解码（排除私有区乱码）；
     - 若 ``best`` 存在且为非 GB 编码，仅在其给出可靠语言连贯性（``coherence > 0`` 且 ``chaos < 0.2``）
       时按探测编码严格解码，拒绝低置信度/损坏字节，绝不绕过探测结果盲猜 ``gb18030`` 制造乱码；
     - 仅当 ``charset-normalizer`` 返回 ``None``（如极短合法中文片段缺乏统计信号）时，
       补一次严格 ``gb18030`` 校验（排除私有区乱码）。
3. **无法可靠解码时明确报错**：重新抛出原始 ``UnicodeDecodeError``，绝不静默替换乱码。
"""

from __future__ import annotations

import charset_normalizer

_GB_ENCODINGS = frozenset({"gb18030", "gbk", "gb2312", "hz"})
_MAX_CHAOS = 0.2


def _has_private_use_chars(text: str) -> bool:
    return any("\ue000" <= ch <= "\uf8ff" for ch in text)


def decode_text_bytes(file_bytes: bytes) -> str:
    """将原始文本字节解码为字符串：UTF-8 严格优先，失败时按探测顺序安全回退。"""

    try:
        return file_bytes.decode("utf-8")
    except UnicodeDecodeError as utf8_err:
        if file_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                return file_bytes.decode("utf-16")
            except UnicodeDecodeError:
                pass

        if b"\x00" in file_bytes:
            raise utf8_err

        best = charset_normalizer.from_bytes(file_bytes).best()
        if best is not None:
            if best.encoding.lower() in _GB_ENCODINGS:
                if best.chaos < _MAX_CHAOS:
                    try:
                        decoded = file_bytes.decode("gb18030")
                        if not _has_private_use_chars(decoded):
                            return decoded
                    except UnicodeDecodeError:
                        pass
            elif best.coherence > 0.0 and best.chaos < _MAX_CHAOS:
                try:
                    return file_bytes.decode(best.encoding)
                except (UnicodeDecodeError, LookupError):
                    pass
            raise utf8_err

        # 仅在 charset-normalizer 返回 None（如极短合法中文字节缺乏统计信号）时兜底 gb18030。
        try:
            decoded = file_bytes.decode("gb18030")
            if not _has_private_use_chars(decoded):
                return decoded
        except UnicodeDecodeError:
            pass

        raise utf8_err
