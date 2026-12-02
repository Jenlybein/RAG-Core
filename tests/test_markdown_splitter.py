"""MarkdownStructuredSplitter：标题栈 / 表格整块 / 节内二次切 / 元数据契约。

全部离线：纯字符串输入，不连数据库、不发模型请求。
"""

from __future__ import annotations

from app.utils.markdown_splitter import MarkdownStructuredSplitter
from app.utils.tokenizer import token_count


def test_split_respects_heading_boundary() -> None:
    """一节内容不应被切到两个不同的 section。"""
    markdown = "# 退款政策\n退款时效为 7 个工作日。\n\n## 申请条件\n需提供订单号与支付凭证。\n"

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert [piece.metadata["heading_path"] for piece in pieces] == [
        "退款政策",
        "退款政策 > 申请条件",
    ]
    assert "退款时效" in pieces[0].text
    assert "退款时效" not in pieces[1].text, "上一节正文不能越过标题边界落到下一节"
    assert "需提供" not in pieces[0].text, "下一节正文不能越过标题边界落到上一节"


def test_section_id_is_deterministic() -> None:
    """同一输入两次 split 的 section_id 相同；不同标题路径的 section_id 不同。"""
    markdown = "# 账户安全\n修改密码需要二次验证。\n"
    splitter = MarkdownStructuredSplitter()

    first = splitter.split(markdown)
    second = splitter.split(markdown)
    other = splitter.split("# 支付方式\n支持扫码与转账。\n")

    assert [piece.metadata["section_id"] for piece in first] == [
        piece.metadata["section_id"] for piece in second
    ]
    assert first[0].metadata["section_id"] != other[0].metadata["section_id"]


def test_h3_starts_new_section() -> None:
    """### 是切片边界：一片一个子节，路径精确到子节。

    h1 下的引导段落自成一片（它不属于任何 h3），这是刻意的：把引导段落塞进
    第一个 h3 会让那片同时讲两件事。
    """
    markdown = (
        "# 退款政策\n背景说明。\n\n### 时限要求\n七个工作日内到账。\n\n# 账户安全\n无关正文。\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert [p.metadata["heading_path"] for p in pieces] == [
        "退款政策",
        "退款政策 > 时限要求",
        "账户安全",
    ]
    assert "背景说明" in pieces[0].text
    assert "七个工作日内到账" in pieces[1].text
    assert "背景说明" not in pieces[1].text, "引导段落不跟着 h3 走"


def test_h4_and_deeper_do_not_start_new_sections() -> None:
    """#### 及更深留在所属章节正文内，不触发 section flush 且绝不渗入 heading_path。

    再深就不切：h4 往往是「请求 / 响应 / 错误码」这类同一件事的附属小节，
    拆开会让每片只剩几个字段名，失去上下文。
    """
    markdown = (
        "# 演示文档\n\n"
        "## 大章一\n\n"
        "### 上传文档\n\n正文 A。\n\n"
        "#### 请求\n\n参数 B。\n\n"
        "#### 响应\n\n字段 C。\n\n"
        "## 大章二\n\n"
        "### 检索\n\n正文 D。\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert [p.metadata["heading_path"] for p in pieces] == [
        "演示文档 > 大章一 > 上传文档",
        "演示文档 > 大章二 > 检索",
    ]
    assert "参数 B" in pieces[0].text
    assert "字段 C" in pieces[0].text


def test_multiple_section_headings_never_collapse_into_one_piece() -> None:
    """多个 h3 必须各自成片，不能像以前那样被并进同一个 h2 片。

    旧行为下一片里装着「子节 1.1」「子节 1.2」，路径只能回落到 h2；新行为下
    每个子节自己一片，路径精确到子节——这正是 h3 成为边界要换来的东西。
    """
    markdown = (
        "# 演示文档\n\n"
        "## 大章一\n\n"
        "### 子节 1.1\n\n正文 A。\n\n"
        "### 子节 1.2\n\n正文 C。\n\n"
        "## 大章二\n\n"
        "### 子节 2.1\n\n正文 D。\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert [p.metadata["heading_path"] for p in pieces] == [
        "演示文档 > 大章一 > 子节 1.1",
        "演示文档 > 大章一 > 子节 1.2",
        "演示文档 > 大章二 > 子节 2.1",
    ]
    for piece in pieces:
        assert piece.metadata["heading_path"].count(" > ") == 2


def test_h4_to_h6_never_leak_into_heading_path_even_on_single_chain() -> None:
    """即使单链 h1 > h2 > h3 > h4 > h5，heading_path 也只停在 h3，h4/h5 标题完整留在正文。"""
    markdown = (
        "# 接口参考\n\n"
        "## 文档管理接口\n\n"
        "### 上传文档\n\n"
        "#### 请求\n\n"
        "##### 鉴权头\n\n"
        "参数 A。\n\n"
        "## 检索接口\n\n"
        "### 检索\n\n正文 C。\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert pieces[0].metadata["heading_path"] == "接口参考 > 文档管理接口 > 上传文档"
    assert "#### 请求" in pieces[0].text
    assert "##### 鉴权头" in pieces[0].text
    assert pieces[1].metadata["heading_path"] == "接口参考 > 检索接口 > 检索"


def test_table_kept_whole() -> None:
    """小表格整块保留，不跨切片。"""
    markdown = (
        "# 价格表\n"
        "\n"
        "| 套餐 | 价格 |\n"
        "| --- | --- |\n"
        "| 基础版 | 99 |\n"
        "| 专业版 | 199 |\n"
        "| 企业版 | 299 |\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    tables = [piece for piece in pieces if piece.metadata["chunk_type"] == "table"]
    assert len(tables) == 1
    assert tables[0].metadata["table_part"] == 1
    assert tables[0].metadata["heading_path"] == "价格表"
    for row in ("| 基础版 | 99 |", "| 专业版 | 199 |", "| 企业版 | 299 |"):
        assert row in tables[0].text


def test_table_rows_are_emitted_alongside_the_whole_table() -> None:
    """一张 8 行表产出 1 个整表片 + 8 个行级片，行级片是「列名=值」。"""
    markdown = (
        "# 价格表\n"
        "\n"
        "| 型号 | 配件 | 单价 |\n"
        "| --- | --- | --- |\n"
        "| XR-2100 | 万兆光模块 | 1180 |\n"
        "| XR-2100 Pro | 万兆光模块 | 1580 |\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    tables = [piece for piece in pieces if piece.metadata["chunk_type"] == "table"]
    rows = [piece for piece in pieces if piece.metadata["chunk_type"] == "table_row"]

    assert len(tables) == 1
    assert len(rows) == 2, "两个数据行各一片"
    assert rows[0].text == "型号=XR-2100，配件=万兆光模块，单价=1180"
    assert rows[1].text == "型号=XR-2100 Pro，配件=万兆光模块，单价=1580"
    for piece in rows:
        assert piece.metadata["heading_path"] == "价格表"
        assert piece.metadata["table_part"] == 1


def test_table_row_skips_blank_cells() -> None:
    """空单元格不产出 `列名=` 这种没有信息量的碎片。"""
    markdown = "# 表\n\n| 型号 | 备注 |\n| --- | --- |\n| XR-2000 |  |\n"

    pieces = MarkdownStructuredSplitter().split(markdown)

    rows = [piece for piece in pieces if piece.metadata["chunk_type"] == "table_row"]
    assert len(rows) == 1
    assert rows[0].text == "型号=XR-2000"
    assert "备注=" not in rows[0].text


def test_large_table_row_pieces_follow_their_group() -> None:
    """分组后行级片沿用该组的 table_part，与整表片对齐。"""
    header = "| 编号 | 名称 |\n| --- | --- |"
    rows = "\n".join(f"| {number} | 商品{number} |" for number in range(1, 13))
    markdown = f"# 库存\n\n{header}\n{rows}\n"
    splitter = MarkdownStructuredSplitter(table_max_rows=5)

    pieces = splitter.split(markdown)

    tables = [piece for piece in pieces if piece.metadata["chunk_type"] == "table"]
    row_pieces = [piece for piece in pieces if piece.metadata["chunk_type"] == "table_row"]
    assert len(tables) == 3
    assert len(row_pieces) == 12
    assert [piece.metadata["table_part"] for piece in tables] == [1, 2, 3]
    assert sorted({piece.metadata["table_part"] for piece in row_pieces}) == [1, 2, 3]
    assert row_pieces[0].text == "编号=1，名称=商品1"


def test_duplicate_table_collapses_with_its_row_pieces() -> None:
    """同一节内重复的表格整体折叠，连同行级片一起跳过。"""
    table = "| 套餐 | 价格 |\n| --- | --- |\n| 基础版 | 99 |\n"
    markdown = f"# 价格\n\n{table}\n{table}"

    pieces = MarkdownStructuredSplitter().split(markdown)

    tables = [piece for piece in pieces if piece.metadata["chunk_type"] == "table"]
    rows = [piece for piece in pieces if piece.metadata["chunk_type"] == "table_row"]
    assert len(tables) == 1
    assert len(rows) == 1


def test_large_table_repeats_header() -> None:
    """超过 table_max_rows 的表按行分组，每组都重复表头。"""
    header = "| 编号 | 名称 |\n| --- | --- |"
    rows = "\n".join(f"| {number} | 商品{number} |" for number in range(1, 13))
    markdown = f"# 库存\n\n{header}\n{rows}\n"
    splitter = MarkdownStructuredSplitter(table_max_rows=5)

    pieces = splitter.split(markdown)

    tables = [piece for piece in pieces if piece.metadata["chunk_type"] == "table"]
    assert len(tables) == 3
    for part, piece in enumerate(tables, start=1):
        assert piece.metadata["table_part"] == part
        assert piece.text.startswith("| 编号 | 名称 |"), "每组第一行必须是表头"
        assert "| --- | --- |" in piece.text, "每组都要带分隔行"


def test_separator_line_is_dropped() -> None:
    """独立一行的 --- 跳过，不进入任何切片。"""
    markdown = "# 说明\n第一段。\n\n---\n\n第二段。\n"

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert len(pieces) == 1
    assert "第一段" in pieces[0].text
    assert "第二段" in pieces[0].text
    assert "---" not in pieces[0].text


def test_short_code_block_kept_whole() -> None:
    """短代码块整块保留，分片序号为 0，并完整保留围栏行。

    围栏在切分前临时剥离以让按语言的语法分隔符生效，切分后重新补齐，
    保证每片代码在折叠交付给 LLM 时仍是合法的 Markdown 代码块。
    """
    markdown = "# 示例\n\n```python\ndef add(a, b):\n    return a + b\n```\n"
    splitter = MarkdownStructuredSplitter(chunk_size=800, chunk_overlap=100)

    pieces = splitter.split(markdown)

    code_pieces = [piece for piece in pieces if piece.metadata["chunk_type"] == "code"]
    assert len(code_pieces) == 1
    assert code_pieces[0].text.startswith("```python\n")
    assert code_pieces[0].text.endswith("\n```")
    assert "def add(a, b):" in code_pieces[0].text
    assert "return a + b" in code_pieces[0].text
    assert code_pieces[0].metadata["heading_path"] == "示例"
    assert code_pieces[0].metadata["code_part"] == 0


def _long_code_block(rows: int = 400) -> str:
    body = "\n".join(f"    value_{number} = {number}" for number in range(rows))
    return f"# 示例\n\n```python\n{body}\n```\n"


def test_long_code_block_is_split_within_window() -> None:
    """上千行代码不再产出超长单片：每片都不超过 chunk_size（**按 token** 计）。"""
    splitter = MarkdownStructuredSplitter(chunk_size=300, chunk_overlap=50)

    pieces = splitter.split(_long_code_block())

    code_pieces = [piece for piece in pieces if piece.metadata["chunk_type"] == "code"]
    assert len(code_pieces) > 1, "上千行代码必须被切开"
    assert all(token_count(piece.text) <= 300 for piece in code_pieces)


def test_code_pieces_have_ascending_part_numbers() -> None:
    """分片序号从 1 开始递增，且各片共享同一章节路径。"""
    splitter = MarkdownStructuredSplitter(chunk_size=800, chunk_overlap=100)

    pieces = splitter.split(_long_code_block())

    code_pieces = [piece for piece in pieces if piece.metadata["chunk_type"] == "code"]
    assert [piece.metadata["code_part"] for piece in code_pieces] == list(
        range(1, len(code_pieces) + 1)
    )
    assert {piece.metadata["heading_path"] for piece in code_pieces} == {"示例"}


def test_code_splits_on_blank_lines_not_mid_statement() -> None:
    """切点优先落在空行，不切在语句中间；每片按行切后均补齐 ```lang 围栏。"""
    blocks = "\n\n".join(f"def function_{number}():\n    return {number}" for number in range(40))
    markdown = f"# 示例\n\n```python\n{blocks}\n```\n"
    splitter = MarkdownStructuredSplitter(chunk_size=300, chunk_overlap=50)

    pieces = splitter.split(markdown)

    code_pieces = [piece for piece in pieces if piece.metadata["chunk_type"] == "code"]
    assert len(code_pieces) > 1

    # 每片都必须补齐 ```python ... ``` 围栏，且围栏内部是原文的连续子串。
    bodies: list[str] = []
    for piece in code_pieces:
        assert piece.text.startswith("```python\n"), piece.text[:30]
        assert piece.text.endswith("\n```"), piece.text[-20:]
        body = piece.text[len("```python\n") : -len("\n```")]
        bodies.append(body)
        assert blocks.find(body.strip("\n")) >= 0, "切片围栏内部必须是原文的子串"

    # 首片从第一行开始，末片到最后一个语句结束——说明既没漏头也没漏尾。
    assert bodies[0].lstrip("\n").startswith("def function_0():")
    assert bodies[-1].rstrip().endswith("return 39")

    # 每片去掉前导空行后，首行必须是完整的语句起点，不能是续行。
    for body in bodies[1:]:
        first_line = body.lstrip("\n").split("\n")[0]
        assert first_line.startswith("def function_"), first_line


def test_code_splits_on_dedent_when_no_blank_lines() -> None:
    """没有空行时也要能切开（按语言的规则回退），且每片不超窗口。"""
    blocks = "\n".join(f"    statement_{number} = {number}" for number in range(60))
    markdown = f"# 示例\n\n```python\nclass Thing:\n{blocks}\n```\n"
    splitter = MarkdownStructuredSplitter(chunk_size=200, chunk_overlap=20)

    pieces = splitter.split(markdown)

    code_pieces = [piece for piece in pieces if piece.metadata["chunk_type"] == "code"]
    assert all(token_count(piece.text) <= 200 for piece in code_pieces)
    assert len(code_pieces) > 1, "没有空行的长代码块也必须被切开"


def test_low_information_pieces_filtered() -> None:
    """空正文、纯标题的 section 不产出切片。"""
    markdown = "# 只有标题\n\n## 也只有标题\n\n### 三级标题\n\n正文。\n"

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert len(pieces) == 1
    assert "正文" in pieces[0].text
    assert MarkdownStructuredSplitter().split("   \n\n \n") == [], "纯空白不应产出切片"


def test_duplicate_filter_is_scoped_to_immediately_preceding_piece() -> None:
    """重复内容只和同一节内紧邻的上一片比较，跨节的重复正文都要保留。"""
    paragraph = "同一段模板句。"
    table = "| 键 | 值 |\n| --- | --- |\n| a | 1 |"
    same_section_table = f"{table}\n\n{table}"
    markdown = (
        f"# 重复小节\n{paragraph}\n\n"
        f"# 重复小节\n{paragraph}\n\n"
        f"# 表格节\n\n{same_section_table}\n\n"
        f"# 后续表格节\n\n{table}\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    paragraphs = [piece for piece in pieces if piece.metadata["heading_path"] == "重复小节"]
    assert len(paragraphs) == 2, "两个不同 section 里的同一段模板句都必须保留"
    assert paragraphs[0].text == paragraphs[1].text

    tables = [piece for piece in pieces if piece.metadata["chunk_type"] == "table"]
    assert len(tables) == 2, "同一节内相邻重复表格折叠为一片，跨节的重复表格保留"
    assert [piece.metadata["heading_path"] for piece in tables] == ["表格节", "后续表格节"]
    assert all(piece.metadata["table_part"] == 1 for piece in tables)


def test_long_section_split_with_overlap() -> None:
    """超长节在节内二次切，带 overlap，且重叠不跨标题边界。"""
    body = "这是一段用于验证节内二次切的正文。" * 40
    markdown = f"# 第一节\n{body}\n\n## 第二节\n下一节的短正文。\n"
    splitter = MarkdownStructuredSplitter(chunk_size=120, chunk_overlap=30)

    pieces = splitter.split(markdown)

    first_section = [piece for piece in pieces if piece.metadata["heading_path"] == "第一节"]
    assert len(first_section) > 1, "超长节应被切成多片"
    assert all("第二节" not in piece.text for piece in first_section), (
        "为凑重叠不能把下一节标题拖进上一节"
    )
    for previous, current in zip(first_section, first_section[1:]):
        assert previous.text[-30:] in current.text, "相邻切片应保留 overlap"
    second_section = [
        piece for piece in pieces if piece.metadata["heading_path"] == "第一节 > 第二节"
    ]
    assert [piece.metadata["order_index"] for piece in second_section] == [0]
    assert "下一节的短正文" in second_section[0].text


def test_list_block_chunk_type_is_list() -> None:
    """以列表项为主的块标为 list。"""
    markdown = "# 步骤\n1. 准备材料\n2. 提交申请\n3. 等待审核\n"

    pieces = MarkdownStructuredSplitter().split(markdown)

    assert len(pieces) == 1
    assert pieces[0].metadata["chunk_type"] == "list"


def test_no_heading_document_uses_empty_heading_path() -> None:
    """无标题文档整篇一节，heading_path 为空。"""
    pieces = MarkdownStructuredSplitter().split("第一段。\n\n第二段。\n")

    assert len(pieces) == 1
    assert pieces[0].metadata["heading_path"] == ""
    assert pieces[0].metadata["parent_section_id"] is None
    assert MarkdownStructuredSplitter().split("") == []


def test_metadata_contract_is_complete() -> None:
    """每片都带齐 6 个键；子节 parent_section_id 等于父节 section_id。"""
    markdown = "# 父章节\n父正文。\n\n## 子章节\n\n| 列 | 值 |\n| --- | --- |\n| a | 1 |\n"

    pieces = MarkdownStructuredSplitter().split(markdown)

    expected_keys = {
        "heading_path",
        "section_part",
        "section_id",
        "parent_section_id",
        "order_index",
        "chunk_type",
        "table_part",
        "code_part",
        "page",
        "page_start",
        "page_end",
    }
    for piece in pieces:
        assert set(piece.metadata) == expected_keys
        assert len(str(piece.metadata["section_id"])) == 64
    parent = next(piece for piece in pieces if piece.metadata["heading_path"] == "父章节")
    child = next(piece for piece in pieces if piece.metadata["heading_path"] == "父章节 > 子章节")
    assert parent.metadata["parent_section_id"] is None
    assert child.metadata["parent_section_id"] == parent.metadata["section_id"]
    assert child.metadata["table_part"] == 1, "非分组表格也算第 1 部分"


# ─────────────────────────────── 节段（第 16 步 #207）


def test_a_long_section_is_cut_into_parts_at_piece_boundaries() -> None:
    """超过阈值的 h2 在**片边界**切成节段：段号递增，每段不超阈值，永不切句。

    这是「一条结果不会上万字」的根：不切的话，一节命中 ≥2 片就要整节返回，
    实测能到上万字。
    """

    paragraphs = [f"第{index}段，这里是一句完整的话。" * 12 for index in range(12)]
    markdown = "## 长节\n\n" + "\n\n".join(paragraphs)

    pieces = MarkdownStructuredSplitter(section_part_max_chars=400).split(markdown)

    parts = [int(piece.metadata["section_part"]) for piece in pieces]
    assert parts == sorted(parts), "段号只能递增，不能跳回上一段"
    assert parts[0] == 0
    assert parts[-1] >= 1, "这么长的节必须被切成多段"

    # 每一段的累计字数不超过阈值——**除非**那一段只有一片、而那一片自己就超长
    # （切块器从不切一片，所以那是唯一允许超阈值的情形）。
    totals: dict[int, int] = {}
    counts: dict[int, int] = {}
    for piece in pieces:
        part = int(piece.metadata["section_part"])
        totals[part] = totals.get(part, 0) + len(piece.text)
        counts[part] = counts.get(part, 0) + 1
    for part, total in totals.items():
        assert total <= 400 or counts[part] == 1, f"第 {part} 段 {total} 字，超过阈值"

    # 每一段都是完整的句子：切点落在片边界，不会从句子中间断开。
    for piece in pieces:
        assert piece.text.strip().endswith("。"), "片尾必须是句号——永不切句"


def test_a_short_section_stays_in_one_part() -> None:
    """正常长度的节永远是第 0 段：切段不能影响绝大多数文档。"""

    markdown = "## 小节\n\n一句话。\n"

    pieces = MarkdownStructuredSplitter(section_part_max_chars=2000).split(markdown)

    assert {int(piece.metadata["section_part"]) for piece in pieces} == {0}


def test_each_part_gets_its_own_section_id() -> None:
    """段与段是**不同的节**：`section_id` 必须不同，否则折叠时又会并回一节。"""

    markdown = "## 长节\n\n" + "\n\n".join(f"第{index}段正文。" * 20 for index in range(10))

    pieces = MarkdownStructuredSplitter(section_part_max_chars=300).split(markdown)

    by_part: dict[int, str] = {}
    for piece in pieces:
        by_part[int(piece.metadata["section_part"])] = str(piece.metadata["section_id"])
    assert len(set(by_part.values())) == len(by_part), "每段一个身份"


# ─────────────────────────────── #235：h4–h6 优先断点 / 原子块 / 超长 h3 装箱


def test_short_h3_with_h4_to_h6_is_never_fragmented() -> None:
    """含 h4–h6 的短 h3 保持整片，不被切碎。"""
    markdown = (
        "# 接口手册\n\n"
        "## 文档接口\n\n"
        "### 创建文档\n\n"
        "概览说明。\n\n"
        "#### 请求参数\n\n"
        "字段 name 必填。\n\n"
        "##### 嵌套字段\n\n"
        "子字段 tag 可选。\n\n"
        "###### 补充说明\n\n"
        "长度不超过 64。\n"
    )

    pieces = MarkdownStructuredSplitter(chunk_size=512, chunk_overlap=50).split(markdown)

    assert len(pieces) == 1
    assert pieces[0].metadata["heading_path"] == "接口手册 > 文档接口 > 创建文档"
    assert "#### 请求参数" in pieces[0].text
    assert "##### 嵌套字段" in pieces[0].text
    assert "###### 补充说明" in pieces[0].text


def test_oversized_h3_prefers_h4_breakpoints_over_mid_subsection_paragraphs() -> None:
    """超窗 h3 优先在 h4 边界切分，保留 h4 标题在子块开头，不把单个 h4 拦腰切断。"""
    # 每个 h4 含两个段落，总计约 65 token；两个 h4 合起来超过 chunk_size=110，
    # 但每个 h4 自身都远小于 110。若不把 h4 当优先断点，递归切分会在段落间断开。
    sub_a = (
        "#### 请求参数\n\n"
        + "请求参数说明第一段，描述租户标识与文档标题的校验规则。" * 2
        + "\n\n"
        + "请求参数说明第二段，描述可选元数据字段的格式与长度限制。" * 2
    )
    sub_b = (
        "#### 响应结构\n\n"
        + "响应结构说明第一段，描述成功返回时的任务编号与状态码。" * 2
        + "\n\n"
        + "响应结构说明第二段，描述异步索引完成后的切片数量与耗时。" * 2
    )
    sub_c = (
        "#### 错误码\n\n"
        + "错误码说明第一段，描述权限不足与配额耗尽时的返回体。" * 2
        + "\n\n"
        + "错误码说明第二段，描述上游模型超时后的降级处理策略。" * 2
    )
    markdown = f"# 接口手册\n\n## 文档接口\n\n### 上传文档\n\n{sub_a}\n\n{sub_b}\n\n{sub_c}\n"

    pieces = MarkdownStructuredSplitter(chunk_size=110, chunk_overlap=20).split(markdown)

    assert len(pieces) == 3, f"应按三个 h4 边界切成 3 片，实际 {len(pieces)} 片"
    assert pieces[0].text.startswith("### 上传文档")
    assert "#### 请求参数" in pieces[0].text
    assert "#### 响应结构" not in pieces[0].text
    assert pieces[1].text.startswith("#### 响应结构")
    assert "响应结构说明第二段" in pieces[1].text
    assert pieces[2].text.startswith("#### 错误码")
    assert "错误码说明第二段" in pieces[2].text
    assert {p.metadata["heading_path"] for p in pieces} == {"接口手册 > 文档接口 > 上传文档"}


def test_oversized_h4_falls_through_to_h5_and_h6_breakpoints() -> None:
    """单个 h4 自身超窗时，继续优先按 h5 / h6 边界切分。"""
    h5_a = "##### 鉴权头\n\n" + "鉴权头携带 Bearer 密钥并在网关完成哈希核验。" * 3
    h5_b = "##### 签名串\n\n" + "签名串按时间窗与随机串拼接后计算摘要防重放。" * 3
    h6_a = "###### 头部字段\n\n" + "头部字段必须全部小写并按字典序排列后再参与签名计算。" * 4
    h6_b = "###### 过期窗口\n\n" + "过期窗口默认五分钟，超过时间窗口的签名请求直接拒绝。" * 4
    markdown = (
        "# 安全规范\n\n## 鉴权\n\n### 签名校验\n\n"
        f"#### 校验细则\n\n{h5_a}\n\n{h5_b}\n\n{h6_a}\n\n{h6_b}\n"
    )

    pieces = MarkdownStructuredSplitter(chunk_size=90, chunk_overlap=15).split(markdown)

    assert len(pieces) >= 4
    assert any(p.text.startswith("##### 签名串") for p in pieces), [p.text[:30] for p in pieces]
    assert any(p.text.startswith("###### 头部字段") for p in pieces), [p.text[:30] for p in pieces]
    assert any(p.text.startswith("###### 过期窗口") for p in pieces), [p.text[:30] for p in pieces]


def test_list_block_stays_grouped_when_section_exceeds_window() -> None:
    """超窗节内的列表尽量整组保留，不因前后正文超窗而被拦腰劈断。"""
    intro = "前置说明段落，详细阐述上线前的环境核对、配置备份与回滚预案准备事项。" * 2
    # 松散列表（条目间有空行）：若仅靠 \n\n 递归切分，前两项会被吸进 intro 片、后两项落入下一片
    checklist = (
        "1. 第一步：确认数据库连接池配置与只读副本延迟正常。\n\n"
        "2. 第二步：执行增量迁移并核对表结构与索引状态。\n\n"
        "3. 第三步：灰度放量百分之十并观测错误率与延迟。\n\n"
        "4. 第四步：全量切流并在控制台标记发布完成。"
    )
    outro = "后续说明段落，描述发布完成后的值守窗口、告警静默解除与复盘文档归档流程。" * 2
    markdown = f"# 发布手册\n\n## 灰度流程\n\n### 操作清单\n\n{intro}\n\n{checklist}\n\n{outro}\n"

    pieces = MarkdownStructuredSplitter(chunk_size=100, chunk_overlap=15).split(markdown)

    list_pieces = [p for p in pieces if p.metadata["chunk_type"] == "list"]
    assert len(list_pieces) == 1, f"列表应整体保留为 1 个 list 片，实际 {[p.text for p in pieces]}"
    for step in ("第一步", "第二步", "第三步", "第四步"):
        assert step in list_pieces[0].text


def test_oversized_h3_packs_into_bounded_section_parts_with_shared_parent() -> None:
    """超过默认 2000 字的超长 h3 按自然边界顺序装箱为 section_part = 0, 1, 2...。"""
    # 6 个 h4 子节，每节约 500 字，总计 ~3000 字 > 默认 2000 字上限
    subsections = "\n\n".join(
        f"#### 子项 {i}\n\n" + f"第 {i} 项详细说明，包含配置参数与注意事项以及排障步骤。" * 18
        for i in range(6)
    )
    markdown = f"# 系统指南\n\n## 核心模块\n\n### 超长配置节\n\n{subsections}\n"

    pieces = MarkdownStructuredSplitter(document_id="doc-h3-pack").split(markdown)

    parts = [int(p.metadata["section_part"]) for p in pieces]
    assert parts == sorted(parts)
    assert parts[0] == 0
    assert parts[-1] >= 1, "超过 2000 字的 h3 必须拆出多个 section_part"
    assert {p.metadata["heading_path"] for p in pieces} == {"系统指南 > 核心模块 > 超长配置节"}
    assert len({p.metadata["parent_section_id"] for p in pieces}) == 1
    assert pieces[0].metadata["parent_section_id"] is not None

    # 每段累计字数不超 2000（单片自身超阈值除外）
    by_part: dict[int, list[str]] = {}
    ids_by_part: dict[int, set[str]] = {}
    for p in pieces:
        part = int(p.metadata["section_part"])
        by_part.setdefault(part, []).append(p.text)
        ids_by_part.setdefault(part, set()).add(str(p.metadata["section_id"]))
    for part, texts in by_part.items():
        joined_len = len("\n\n".join(texts))
        assert joined_len <= 2000 or len(texts) == 1, (
            f"section_part={part} 合计 {joined_len} 字超限"
        )
        assert len(ids_by_part[part]) == 1
    all_section_ids = [next(iter(ids)) for ids in ids_by_part.values()]
    assert len(set(all_section_ids)) == len(all_section_ids), (
        "不同 section_part 必须拥有不同 section_id"
    )


def test_table_rows_inherit_parent_table_section_part_and_section_id() -> None:
    """表格的行级片必须与其所属整表片共享同一 section_part 与 section_id，不被装箱拆散。"""
    header = "| 型号 | 规格说明 | 适用场景 |\n| --- | --- | --- |"
    rows = "\n".join(
        f"| XR-{2000 + i} | 万兆双光口高可用网关模块第 {i} 款 | 适用于中型分支机构接入场景 |"
        for i in range(8)
    )
    markdown = f"# 硬件清单\n\n## 网关选型\n\n### 型号对比\n\n{header}\n{rows}\n"

    # 整表约 400 字，8 个行级片合计约 380 字；若行级片被重复计入字数预算，
    # 在 section_part_max_chars=500 下后几行会被推到 section_part=1，导致无法折回整表。
    pieces = MarkdownStructuredSplitter(
        document_id="doc-table-part",
        section_part_max_chars=500,
    ).split(markdown)

    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]
    row_pieces = [p for p in pieces if p.metadata["chunk_type"] == "table_row"]
    assert len(tables) == 1
    assert len(row_pieces) == 8
    table_part_no = tables[0].metadata["section_part"]
    table_section_id = tables[0].metadata["section_id"]
    for row in row_pieces:
        assert row.metadata["section_part"] == table_part_no, "行级片不能被切进另一个 section_part"
        assert row.metadata["section_id"] == table_section_id, "行级片必须与整表片共享 section_id"


def test_untitled_long_plain_text_packs_cleanly_into_section_parts() -> None:
    """无标题长纯文本归入根节（heading_path=''），并按 section_part_max_chars 顺序装箱。"""
    paragraphs = [
        f"第 {i} 段纯文本记录，用于验证无标题文档的平滑切块与装箱。" * 10 for i in range(12)
    ]
    plain_text = "\n\n".join(paragraphs)

    pieces = MarkdownStructuredSplitter(
        chunk_size=120,
        chunk_overlap=20,
        document_id="doc-untitled",
        section_part_max_chars=600,
    ).split(plain_text)

    assert len(pieces) >= 4
    assert {p.metadata["heading_path"] for p in pieces} == {""}
    assert all(p.metadata["parent_section_id"] is None for p in pieces)
    parts = [int(p.metadata["section_part"]) for p in pieces]
    assert parts == sorted(parts)
    assert parts[0] == 0
    assert parts[-1] >= 1


def test_oversized_h4_or_h5_never_drops_leading_parent_heading() -> None:
    """超窗 h3 紧跟超窗 h4（或 h4 紧跟超窗 h5）时，绝不把前导标题当作孤立纯标题丢弃。"""
    long_h4_body = (
        "第一段较长说明，用于撑爆单个窗口并触发深层标题切分流程。" * 6
        + "\n\n"
        + "第二段较长说明，验证前导标题完整保留在第一片开头而不是被静默过滤。" * 6
    )
    markdown = (
        "# 手册\n\n"
        "## 配置\n\n"
        "### 主节标题\n\n"
        "#### 超窗子节一\n\n"
        f"{long_h4_body}\n\n"
        "#### 子节二\n\n"
        "简短收尾说明。\n"
    )

    pieces = MarkdownStructuredSplitter(chunk_size=90, chunk_overlap=10).split(markdown)

    assert len(pieces) >= 3
    assert pieces[0].text.startswith("### 主节标题"), (
        f"前导 ### 标题被丢弃：{pieces[0].text[:40]!r}"
    )
    assert "#### 超窗子节一" in pieces[0].text
    assert {p.metadata["heading_path"] for p in pieces} == {"手册 > 配置 > 主节标题"}

    # 同样覆盖 h4 紧跟超窗 h5 的场景
    long_h5_body = "超窗五级子节详细规则说明，确保四级标题与五级标题都不会丢失。" * 10
    markdown_h5 = (
        "# 手册\n\n"
        "## 配置\n\n"
        "### 主节标题\n\n"
        "#### 四级标题\n\n"
        "##### 超窗五级子节\n\n"
        f"{long_h5_body}\n\n"
        "##### 五级收尾\n\n"
        "简短说明。\n"
    )
    pieces_h5 = MarkdownStructuredSplitter(chunk_size=80, chunk_overlap=10).split(markdown_h5)
    assert pieces_h5[0].text.startswith("### 主节标题")
    assert "#### 四级标题" in pieces_h5[0].text
    assert "##### 超窗五级子节" in pieces_h5[0].text


def test_custom_char_slicer_splits_fenced_code_without_calling_global_token_count(
    monkeypatch,
) -> None:
    """注入自定义字符切片器时，代码围栏开销与窗口判断都不得强调全局 token_count()。"""
    from app.utils import markdown_splitter as mod

    def _forbidden_token_count(_text: str) -> int:
        raise AssertionError("自定义 slicer 路径不应调用全局 token_count()")

    monkeypatch.setattr(mod, "token_count", _forbidden_token_count)

    def char_slicer(text: str, size: int, overlap: int, _marker: str) -> list[str]:
        stripped = text.strip("\n")
        if len(stripped) <= size:
            return [stripped]
        step = max(1, size - overlap)
        return [stripped[i : i + size] for i in range(0, len(stripped), step)]

    markdown = "# 示例\n\n```python\n" + "x = 12345\n" * 8 + "```\n"
    splitter = MarkdownStructuredSplitter(chunk_size=40, chunk_overlap=5, slicer=char_slicer)

    pieces = splitter.split(markdown)

    code_pieces = [p for p in pieces if p.metadata["chunk_type"] == "code"]
    assert len(code_pieces) >= 2
    assert all(p.text.startswith("```python\n") and p.text.endswith("\n```") for p in code_pieces)
    assert all(len(p.text) <= 40 for p in code_pieces)


def test_tilde_and_four_backtick_fences_preserve_comments_and_fence_markers() -> None:
    """支持 ~~~ 与 ≥4 反引号围栏：围栏内 # 注释不当成标题，切分重包保留原始围栏符号与长度。"""
    body_lines = "\n".join(f"# comment line {i}\nvalue_{i} = {i}" for i in range(30))
    markdown = (
        "# 脚本参考\n\n"
        "## 部署脚本\n\n"
        "~~~python\n"
        f"{body_lines}\n"
        "~~~\n\n"
        "````markdown\n"
        "```python\n"
        "# nested comment\n"
        "print(1)\n"
        "```\n"
        "````\n"
    )

    pieces = MarkdownStructuredSplitter(chunk_size=120, chunk_overlap=10).split(markdown)

    code_pieces = [p for p in pieces if p.metadata["chunk_type"] == "code"]
    tilde_pieces = [p for p in code_pieces if p.text.startswith("~~~python\n")]
    quad_pieces = [p for p in code_pieces if p.text.startswith("````markdown\n")]

    assert len(tilde_pieces) >= 2, "长 ~~~ 代码块应被切开并保留 ~~~python 围栏"
    assert all(p.text.endswith("\n~~~") for p in tilde_pieces)
    assert len(quad_pieces) == 1, "四反引号围栏内的三反引号不得提前闭合"
    assert quad_pieces[0].text.endswith("\n````")
    assert "# nested comment" in quad_pieces[0].text
    # 围栏内的 # comment 绝不能变成章节标题
    assert {p.metadata["heading_path"] for p in pieces} == {"脚本参考 > 部署脚本"}


def test_multiple_tables_in_same_leaf_section_get_distinct_table_parts() -> None:
    """同一叶子 h3 节内包含两张不同表格时，必须分配递增且不冲突的 table_part。"""
    markdown = (
        "# 硬件参数\n\n"
        "## 型号规格\n\n"
        "### XR-2100\n\n"
        "| 接口 | 数量 |\n"
        "| --- | --- |\n"
        "| 万兆光口 | 4 |\n\n"
        "供电参数如下：\n\n"
        "| 电源 | 功耗 |\n"
        "| --- | --- |\n"
        "| 双冗余 AC | 65W |\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]
    rows = [p for p in pieces if p.metadata["chunk_type"] == "table_row"]

    assert len(tables) == 2
    assert [t.metadata["table_part"] for t in tables] == [1, 2]
    assert [r.metadata["table_part"] for r in rows] == [1, 2]
    assert rows[0].text == "接口=万兆光口，数量=4"
    assert rows[1].text == "电源=双冗余 AC，功耗=65W"


# ─────────────────────────────── #290：受保护语法区间与表格分片前提说明


def test_window_split_preserves_display_math_block_intact() -> None:
    """超窗切分遇到多行 LaTeX 块级公式 $$...$$ 时，必须在公式外部断句，不产生残缺公式。"""
    formula = (
        "$$\n"
        "\\text{Score}(q, d) = \\sum_{i=1}^{n} \\text{IDF}(q_i) \\cdot "
        "\\frac{f(q_i, d) \\cdot (k_1 + 1)}{f(q_i, d) + k_1 \\cdot (1 - b + b \\cdot |d| / \\text{avgdl})}\n"
        "$$"
    )
    prefix = (
        "本节说明混合检索中的 BM25 词项打分规则，用于在召回阶段平衡词频饱和度与文档长度归一化。"
    )
    suffix = (
        "在实际索引管线中，词项打分还会与向量余弦相似度按加权融合公式合并，最终输出候选排序列表。"
    )
    markdown = f"# 排序算法\n\n{prefix}\n\n{formula}\n\n{suffix}\n"

    # 窗口大于单个公式，但小于 prefix + formula，迫使切分器在公式边界外断句
    assert token_count(formula) <= 100 < token_count(markdown)
    pieces = MarkdownStructuredSplitter(chunk_size=100, chunk_overlap=10).split(markdown)

    assert len(pieces) >= 2
    assert any(formula in piece.text for piece in pieces), (
        f"块级公式必须完整落在某个切片中，实际切片：{[p.text for p in pieces]}"
    )
    for piece in pieces:
        assert piece.text.count("$$") % 2 == 0, f"切片出现未配对的 $$ 标记：{piece.text!r}"


def test_window_split_preserves_inline_math_images_and_links() -> None:
    """超窗切分遇到行内公式 $...$、Markdown 图片与超链接时，必须保持完整语法结构。"""
    inline_math = r"$\text{RRF}(d) = \sum_{r \in R} \frac{1}{k + \text{rank}_r(d)}$"
    image = "![混合检索整体架构示意图](https://cdn.example.com/rag/hybrid-retrieval-arch-v2.png)"
    link = "[RFC 9110 规范说明](https://en.wikipedia.org/wiki/HTTP_(protocol))"

    markdown = (
        "# 检索设计\n\n"
        + "第一段背景说明，用于填充前半段窗口容量，确保后续行内公式恰好跨在默认切点上。" * 2
        + f"核心融合得分定义为 {inline_math}，其中平滑常数默认取 60。"
        + "第二段过渡说明，继续填充窗口容量，确保图片语法紧贴下一处切分边界。" * 2
        + f"架构图见 {image}。"
        + "第三段补充说明，用于确保超链接语法处于窗口边界附近而不被截断。" * 2
        + f"协议细节参考 {link}，并遵守服务端限流约定。\n"
    )

    pieces = MarkdownStructuredSplitter(chunk_size=70, chunk_overlap=10).split(markdown)

    assert len(pieces) >= 3
    assert any(inline_math in piece.text for piece in pieces), "行内公式不得被切碎"
    assert any(image in piece.text for piece in pieces), "Markdown 图片标记不得被切碎"
    assert any(link in piece.text for piece in pieces), "Markdown 超链接标记不得被切碎"
    assert all(token_count(piece.text) <= 70 for piece in pieces)


def test_oversized_single_protected_span_degrades_safely_without_infinite_loop() -> None:
    """单个受保护元素本身超过整窗上限时，必须安全退化切分、不死循环且不超窗。"""
    huge_terms = " + ".join(f"w_{i} x_{i}" for i in range(40))
    huge_formula = f"$$\n{huge_terms}\n$$"
    huge_url = "https://cdn.example.com/" + "/".join(f"segment-{i}" for i in range(30))
    huge_link = f"[超长归档文档索引链接]({huge_url})"

    assert token_count(huge_formula) > 40
    assert token_count(huge_link) > 40

    markdown = f"# 极限边界\n\n{huge_formula}\n\n{huge_link}\n"
    pieces = MarkdownStructuredSplitter(chunk_size=40, chunk_overlap=5).split(markdown)

    assert len(pieces) >= 4
    assert all(piece.text.strip() for piece in pieces)
    assert all(token_count(piece.text) <= 40 for piece in pieces)
    # 退化按字符硬切时单个词可能跨片边界，去掉拼接换行后应完整保留首尾信息
    combined = "".join(piece.text for piece in pieces)
    assert "w_0 x_0" in combined
    assert "w_39 x_39" in combined
    assert "segment-0" in combined
    assert "segment-29" in combined


def test_currency_dollar_signs_are_not_misread_as_inline_math() -> None:
    """普通货币金额（如 $100 与 $200）不应被误判为跨句行内公式而阻止正常切分。"""
    from app.utils.window_splitter import text_pieces

    body = (
        "基础套餐每月 $100 起步，包含标准知识库容量与常规技术支持服务。"
        + "这是一段补充说明文本，用于拉长两个金额之间的距离，验证切分窗口不会被错误锁死。" * 4
        + "企业套餐每月 $200 起步，包含专属并发配额与独立审计日志。"
    )

    pieces = text_pieces(body, size=50, overlap=5)

    assert len(pieces) >= 3
    assert all(token_count(piece) <= 50 for piece in pieces)
    assert any("$100" in piece and "$200" not in piece for piece in pieces)
    assert any("$200" in piece and "$100" not in piece for piece in pieces)


def test_multipart_table_carries_short_preceding_lead_in_with_repeated_header() -> None:
    """大表格拆分为多片时，紧邻表前的简短前提说明应随表头一起附带在每个分片中。"""
    lead_in = "以下报价均以人民币（万元）计价，统计口径为不含税年度订阅价："
    header = "| 型号 | 单价 |\n| --- | --- |"
    rows = "\n".join(f"| XR-{i} | {10 + i} |" for i in range(1, 11))
    markdown = f"# 报价目录\n\n{lead_in}\n\n{header}\n{rows}\n"

    pieces = MarkdownStructuredSplitter(table_max_rows=4).split(markdown)

    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]
    row_pieces = [p for p in pieces if p.metadata["chunk_type"] == "table_row"]
    assert len(tables) == 3
    assert [t.metadata["table_part"] for t in tables] == [1, 2, 3]
    for table in tables:
        assert table.text.startswith(f"{lead_in}\n\n| 型号 | 单价 |"), table.text[:80]
        assert "| --- | --- |" in table.text
    assert len(row_pieces) == 10
    assert row_pieces[0].text == "型号=XR-1，单价=11"


def test_multipart_table_skips_long_or_multisentence_preceding_paragraphs() -> None:
    """表前为长段落、多句段落或列表时，多片表格不应误拼接为前提说明。"""
    multi_sentence = "本节介绍年度定价规则。所有企业客户均享受阶梯折扣。详情见下表："
    long_single_sentence = "以下表格汇总了华北、华东、华南、西南四大核心区域在 2025 财年第一季度至第四季度全部标准版与企业版订阅订单的税前及税后明细数据，涵盖硬件网关、软件授权与运维服务三大产品线，统计口径按财务结算日归集并已剔除测试单据："
    header = "| 型号 | 单价 |\n| --- | --- |"
    rows = "\n".join(f"| M-{i} | {i * 10} |" for i in range(1, 10))

    markdown = (
        f"# 案例一\n\n{multi_sentence}\n\n{header}\n{rows}\n\n"
        f"# 案例二\n\n{long_single_sentence}\n\n{header}\n{rows}\n\n"
        f"# 案例三\n\n- 列表条目一\n- 列表条目二\n\n{header}\n{rows}\n"
    )

    pieces = MarkdownStructuredSplitter(table_max_rows=4).split(markdown)
    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]

    assert len(tables) == 9
    for table in tables:
        assert table.text.startswith("| 型号 | 单价 |"), f"不应误拼接表前段落：{table.text[:60]!r}"


def test_single_part_table_does_not_duplicate_preceding_lead_in() -> None:
    """未拆分的单片表格无需在表格片内重复拼接表前说明句。"""
    lead_in = "单位：人民币（元）："
    markdown = (
        f"# 价格表\n\n{lead_in}\n\n"
        "| 套餐 | 价格 |\n"
        "| --- | --- |\n"
        "| 基础版 | 99 |\n"
        "| 专业版 | 199 |\n"
    )

    pieces = MarkdownStructuredSplitter(table_max_rows=10).split(markdown)
    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]

    assert len(tables) == 1
    assert tables[0].text.startswith("| 套餐 | 价格 |")
    assert lead_in not in tables[0].text


# ─────────────────────────────── #288：PDF 页码注释锚点与切块页码区间（含历史兼容）


def test_page_anchors_stripped_from_content_and_keep_cross_page_section_continuous() -> None:
    """跨页同一章节保持统一 heading_path 与 section_id，正文剥离锚点注释，元数据记录 page_start..page_end。"""
    markdown = (
        "<!-- rag:page=1 -->\n\n"
        "# 系统部署指南\n\n"
        "## 安装步骤\n\n"
        "第 1 页内容：先检查机架导轨与供电。\n\n"
        "<!-- rag:page=2 -->\n\n"
        "第 2 页续写：完成设备上架并连接万兆光口。\n\n"
        "<!-- rag:page=3 -->\n\n"
        "第 3 页续写：通电自检并核对指示灯状态。\n\n"
        "## 验收标准\n\n"
        "第 3 页独立章节：连续运行 24 小时无告警。\n"
    )

    pieces = MarkdownStructuredSplitter(document_id="doc-pdf-cross-page").split(markdown)

    assert len(pieces) == 2
    install, accept = pieces

    assert install.metadata["heading_path"] == "系统部署指南 > 安装步骤"
    assert install.metadata["page"] == 1
    assert install.metadata["page_start"] == 1
    assert install.metadata["page_end"] == 3
    assert "<!-- rag:page=" not in install.text
    assert "\n\n\n" not in install.text
    assert "第 1 页内容" in install.text
    assert "第 2 页续写" in install.text
    assert "第 3 页续写" in install.text

    assert accept.metadata["heading_path"] == "系统部署指南 > 验收标准"
    assert accept.metadata["page"] == 3
    assert accept.metadata["page_start"] == 3
    assert accept.metadata["page_end"] == 3
    assert "<!-- rag:page=" not in accept.text
    assert accept.metadata["parent_section_id"] == install.metadata["parent_section_id"]


def test_cross_page_oversized_section_tracks_per_chunk_page_ranges() -> None:
    """超窗跨页章节切分为多片后，共享同一 section_id 且每片准确记录自身的物理页码区间。"""
    p1 = "第一页长段落，详细描述设备开箱验货与静电防护规范。" * 10
    p2 = "第二页长段落，详细描述机柜上架定位与双路电源接线要求。" * 10
    p3 = "第三页长段落，详细描述光纤熔接损耗测试与业务割接步骤。" * 10
    markdown = (
        "<!-- rag:page=1 -->\n\n"
        "# 施工规范\n\n"
        "## 实施细则\n\n"
        f"{p1}\n\n"
        "<!-- rag:page=2 -->\n\n"
        f"{p2}\n\n"
        "<!-- rag:page=3 -->\n\n"
        f"{p3}\n"
    )

    pieces = MarkdownStructuredSplitter(
        chunk_size=140,
        chunk_overlap=20,
        document_id="doc-cross-window",
        section_part_max_chars=10000,
    ).split(markdown)

    assert len(pieces) >= 3
    assert {p.metadata["heading_path"] for p in pieces} == {"施工规范 > 实施细则"}
    assert len({p.metadata["section_id"] for p in pieces}) == 1, "跨页同节必须保持统一 section_id"
    assert all("<!-- rag:page=" not in p.text for p in pieces)

    # 首片从第 1 页开始，末片在第 3 页结束，且每片满足 page == page_start <= page_end
    assert pieces[0].metadata["page_start"] == 1
    assert pieces[-1].metadata["page_end"] == 3
    for piece in pieces:
        p_start = piece.metadata["page_start"]
        p_end = piece.metadata["page_end"]
        assert isinstance(p_start, int) and isinstance(p_end, int)
        assert piece.metadata["page"] == p_start
        assert p_start <= p_end

    # 页码应随切片顺序单调不减，且并非所有片都被粗暴标成 1..3
    starts = [int(p.metadata["page_start"]) for p in pieces]
    assert starts == sorted(starts)
    assert any(p.metadata["page_end"] == 1 for p in pieces), "仅含第 1 页内容的片应标为 1..1"
    assert any(p.metadata["page_start"] == 3 for p in pieces), "仅含第 3 页内容的片应标为 3..3"


def test_page_anchor_inside_fenced_code_block_is_preserved_as_literal_text() -> None:
    """代码围栏内的 `<!-- rag:page=N -->` 是示例正文，不得被剥离也不得改变当前页号或触发锚点模式。"""
    markdown = (
        "# 文档规范\n\n"
        "示例锚点写法：\n\n"
        "```markdown\n"
        "<!-- rag:page=99 -->\n"
        "# 示例标题\n"
        "```\n\n"
        "正文结束。\n"
    )

    pieces = MarkdownStructuredSplitter().split(markdown)

    code_pieces = [p for p in pieces if p.metadata["chunk_type"] == "code"]
    assert len(code_pieces) == 1
    assert "<!-- rag:page=99 -->" in code_pieces[0].text
    assert all(p.metadata["page"] is None for p in pieces)
    assert all(p.metadata["page_start"] is None for p in pieces)
    assert all(p.metadata["page_end"] is None for p in pieces)


def test_legacy_page_heading_backward_compatibility_when_no_anchors() -> None:
    """未包含注释锚点的历史文档仍通过 `## 第 N 页` 识别物理页码，向后兼容无回归。"""
    legacy_markdown = (
        "## 第 1 页\n\n"
        "## 安装前准备\n\n"
        "检查包装清单与配件。\n\n"
        "## 第 2 页\n\n"
        "## 上架步骤\n\n"
        "使用导轨完成设备上架。\n\n"
        "## 第 3 页\n\n"
        "纯第 3 页正文内容。\n"
    )

    pieces = MarkdownStructuredSplitter().split(legacy_markdown)

    assert len(pieces) == 3
    assert [p.metadata["page"] for p in pieces] == [1, 2, 3]
    assert [p.metadata["page_start"] for p in pieces] == [1, 2, 3]
    assert [p.metadata["page_end"] for p in pieces] == [1, 2, 3]
    assert "安装前准备" in pieces[0].text
    assert "上架步骤" in pieces[1].text
    assert "纯第 3 页正文内容" in pieces[2].text


def test_end_to_end_registry_pdf_to_splitter_preserves_cross_page_section_and_pages(
    monkeypatch,
) -> None:
    """端到端接缝：ParserRegistry 解析多页 PDF → MarkdownStructuredSplitter 切块。"""
    from dataclasses import dataclass, field

    import pdf_inspector

    from app.providers.parsers import get_parser_registry

    @dataclass
    class _Prov:
        page_number: int
        source: str
        warnings: list[str] = field(default_factory=list)

    @dataclass
    class _Pg:
        page_number: int
        markdown: str
        provenance: _Prov

    @dataclass
    class _Res:
        markdown: str
        pages: list[_Pg]
        page_count: int
        pages_routed_to_ocr: list[int]
        pages_recommending_hosted: list[int]

    def _stub_pdf(*_args, **_kwargs) -> _Res:
        return _Res(
            markdown="",
            pages=[
                _Pg(
                    1,
                    "# 产品白皮书\n\n## 架构设计\n\n第一页阐述接入层与路由策略。",
                    _Prov(1, "native"),
                ),
                _Pg(2, "第二页继续阐述存储层与索引构建机制。", _Prov(2, "native")),
                _Pg(3, "## 性能基准\n\n第三页展示压测数据与延迟分位。", _Prov(3, "native")),
            ],
            page_count=3,
            pages_routed_to_ocr=[],
            pages_recommending_hosted=[],
        )

    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _stub_pdf)

    parsed = get_parser_registry().parse(b"%PDF-1.7", filename="whitepaper.pdf")
    assert "## 第 1 页" not in parsed.content
    assert "<!-- rag:page=1 -->" in parsed.content
    assert "<!-- rag:page=2 -->" in parsed.content
    assert "<!-- rag:page=3 -->" in parsed.content

    pieces = MarkdownStructuredSplitter(document_id="doc-e2e-pdf").split(parsed.content)

    assert len(pieces) == 2
    arch, bench = pieces
    assert arch.metadata["heading_path"] == "产品白皮书 > 架构设计"
    assert arch.metadata["page"] == 1
    assert arch.metadata["page_start"] == 1
    assert arch.metadata["page_end"] == 2
    assert "第一页阐述接入层" in arch.text
    assert "第二页继续阐述存储层" in arch.text
    assert "<!-- rag:page=" not in arch.text

    assert bench.metadata["heading_path"] == "产品白皮书 > 性能基准"
    assert bench.metadata["page"] == 3
    assert bench.metadata["page_start"] == 3
    assert bench.metadata["page_end"] == 3
    assert "第三页展示压测数据" in bench.text
    assert "<!-- rag:page=" not in bench.text
    assert arch.metadata["parent_section_id"] == bench.metadata["parent_section_id"]


def test_end_to_end_registry_pdf_cross_page_repairs_flow_into_splitter(monkeypatch) -> None:
    """端到端接缝：多页 PDF 经 ParserRegistry 规整（去页眉页脚、续表合并、断句拼接、保护代码块）再切块。"""
    from dataclasses import dataclass, field

    import pdf_inspector

    from app.providers.parsers import get_parser_registry

    @dataclass
    class _Prov:
        page_number: int
        source: str
        warnings: list[str] = field(default_factory=list)

    @dataclass
    class _Pg:
        page_number: int
        markdown: str
        provenance: _Prov

    @dataclass
    class _Res:
        markdown: str
        pages: list[_Pg]
        page_count: int
        pages_routed_to_ocr: list[int]
        pages_recommending_hosted: list[int]

    code_sample = (
        "```markdown\n"
        "<!-- rag:page=9 -->\n"
        "ACME 内部文档\n"
        "| 型号 | 单价 |\n"
        "| --- | --- |\n"
        "| DEMO | 0 |\n"
        "第 9 页\n"
        "```"
    )

    def _stub_pdf(*_args, **_kwargs) -> _Res:
        return _Res(
            markdown="",
            pages=[
                _Pg(
                    1,
                    "ACME 内部文档\n\n"
                    "# 采购规范\n\n"
                    "## 报价明细\n\n"
                    "所有设备在交付前均需通过出厂老化测试并由质检团队\n\n"
                    "第 1 页",
                    _Prov(1, "native"),
                ),
                _Pg(
                    2,
                    "ACME 内部文档\n\n"
                    "出具正式验收报告。\n\n"
                    "| 型号 | 单价 |\n"
                    "| --- | --- |\n"
                    "| XR-100 | 1200 |\n\n"
                    "2 / 4",
                    _Prov(2, "native"),
                ),
                _Pg(
                    3,
                    "ACME 内部文档\n\n"
                    "| 型号 | 单价 |\n"
                    "| --- | --- |\n"
                    "| XR-200 | 2400 |\n\n"
                    f"{code_sample}\n\n"
                    "- 3 -",
                    _Prov(3, "native"),
                ),
                _Pg(
                    4,
                    "ACME 内部文档\n\n"
                    "## 交付周期\n\n"
                    "标准机型在合同签订后 10 个工作日内发货。\n\n"
                    "Page 4 of 4",
                    _Prov(4, "native"),
                ),
            ],
            page_count=4,
            pages_routed_to_ocr=[],
            pages_recommending_hosted=[],
        )

    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _stub_pdf)

    parsed = get_parser_registry().parse(b"%PDF-1.7", filename="procurement.pdf")
    pieces = MarkdownStructuredSplitter(document_id="doc-e2e-repair").split(parsed.content)

    # 1. 页眉与纯页码行不得污染任何非代码切片
    non_code = [p for p in pieces if p.metadata["chunk_type"] != "code"]
    for piece in non_code:
        assert "ACME 内部文档" not in piece.text
        assert "第 1 页" not in piece.text
        assert "2 / 4" not in piece.text
        assert "- 3 -" not in piece.text
        assert "Page 4 of 4" not in piece.text
        assert "<!-- rag:page=" not in piece.text

    # 2. 跨页断句柔和拼接
    quote_prose = [
        p
        for p in pieces
        if p.metadata["heading_path"] == "采购规范 > 报价明细"
        and p.metadata["chunk_type"] == "prose"
    ]
    assert len(quote_prose) == 1
    assert (
        "所有设备在交付前均需通过出厂老化测试并由质检团队出具正式验收报告。" in quote_prose[0].text
    )
    assert quote_prose[0].metadata["page_start"] == 1
    assert quote_prose[0].metadata["page_end"] == 2

    # 3. 跨页续表合并 + 去重表头 + 页码跨度与逐行页码
    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]
    rows = [p for p in pieces if p.metadata["chunk_type"] == "table_row"]
    assert len(tables) == 1
    assert tables[0].text.count("| 型号 | 单价 |") == 1
    assert "| XR-100 | 1200 |\n| XR-200 | 2400 |" in tables[0].text
    assert tables[0].metadata["page"] == 2
    assert tables[0].metadata["page_start"] == 2
    assert tables[0].metadata["page_end"] == 3
    assert [r.text for r in rows] == ["型号=XR-100，单价=1200", "型号=XR-200，单价=2400"]
    assert [r.metadata["page"] for r in rows] == [2, 3]

    # 4. 围栏代码块内容原样保留
    code_pieces = [p for p in pieces if p.metadata["chunk_type"] == "code"]
    assert len(code_pieces) == 1
    assert code_pieces[0].text == code_sample
    assert code_pieces[0].metadata["page_start"] == 3
    assert code_pieces[0].metadata["page_end"] == 3

    # 5. 第 4 页新章节独立且页码准确
    delivery = [p for p in pieces if p.metadata["heading_path"] == "采购规范 > 交付周期"]
    assert len(delivery) == 1
    assert delivery[0].metadata["page_start"] == 4
    assert delivery[0].metadata["page_end"] == 4


def test_multiline_display_math_with_list_like_lines_is_not_split_by_list_grouper() -> None:
    """多行 $$...$$ 公式内的 ``- x`` / ``1. y`` 不得被误判为 Markdown 列表而在送达 window_splitter 前撕裂。"""
    from app.utils.window_splitter import make_slicer

    math_block = "$$\n\\begin{aligned}\nf(x) &= a\n- x\n1. y\n\\end{aligned}\n$$"
    text = (
        "## 推导过程\n\n"
        "前置说明文字用于把本节撑过窗口上限，确保触发 _split_preserving_lists 路径。\n\n"
        f"{math_block}\n\n"
        "- 第一条真实列表项说明边界条件\n"
        "- 第二条真实列表项说明收敛条件\n"
    )

    splitter = MarkdownStructuredSplitter(
        chunk_size=90,
        chunk_overlap=10,
        slicer=make_slicer(len),
        document_id="doc-math-list-guard",
    )
    pieces = splitter.split(text)

    assert len(pieces) >= 2
    matching = [p for p in pieces if math_block in p.text]
    assert len(matching) == 1, f"公式块被撕裂：{[p.text for p in pieces]}"
    assert any("- 第一条真实列表项说明边界条件" in p.text for p in pieces)
