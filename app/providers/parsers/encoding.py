"""文本类解析器的统一字节解码入口（#289）。

策略：
1. **严格 UTF-8 优先**：零额外开销直通，UTF-8 文件（含带 BOM 的 UTF-8）直接返回。
2. **仅在 UTF-8 失败时回退**：
   - 若带 UTF-16 BOM（``0xFF 0xFE`` / ``0xFE 0xFF``），尝试严格 UTF-16 解码；
   - 含 NUL 字节（``0x00``）的非 UTF-16 字节直接视为二进制损坏，抛出原始 ``UnicodeDecodeError``；
   - 使用已安装的 ``charset-normalizer`` 探测编码：若命中 GB 系列编码（``gb18030`` / ``gbk`` / ``gb2312`` / ``hz``），
     统一用超集 ``gb18030`` 严格解码；
   - 对短文本或含 GB18030 扩展字符导致探测器信号不足的场景，补一次严格 ``gb18030`` 校验
     （排除私有区乱码）；
   - 若仍未命中，仅在 ``charset-normalizer`` 给出可靠语言连贯性（``coherence > 0`` 且 ``chaos < 0.2``）
     时按探测编码严格解码，避免把 ``b"<h1>\\xff\\xfe</h1>"`` 等损坏字节误判成冷门单字节编码。
3. **无法可靠解码时明确报错**：重新抛出原始 ``UnicodeDecodeError``，绝不静默替换乱码。
"""

from __future__ import annotations

import charset_normalizer

_GB_ENCODINGS = frozenset({"gb18030", "gbk", "gb2312", "hz"})
_MAX_CHAOS = 0.2


def _has_private_use_chars(text: str) -> bool:
    return any("\ue000" <= ch <= "\uf8ff" for ch in text)


def decode_text_bytes(file_bytes: bytes) -> str:
    """将原始文本字节解码为字符串：UTF-8 严格优先，失败时回退到 GB18030/GBK 及编码探测。"""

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
        if best is not None and best.encoding.lower() in _GB_ENCODINGS:
            try:
                return file_bytes.decode("gb18030")
            except UnicodeDecodeError:
                pass

        # 短文本或含 GB18030 扩展区字符时，统计探测器可能误判为 cp949 或返回 None；
        # 补一次严格 gb18030 解码（无效字节序列会直接失败，不会误吃二进制垃圾）。
        try:
            decoded = file_bytes.decode("gb18030")
            if not _has_private_use_chars(decoded):
                return decoded
        except UnicodeDecodeError:
            pass

        if best is not None and best.coherence > 0.0 and best.chaos < _MAX_CHAOS:
            try:
                return file_bytes.decode(best.encoding)
            except (UnicodeDecodeError, LookupError):
                pass

        raise utf8_err
