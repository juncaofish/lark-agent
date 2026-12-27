import json

from app.services.progress import ProgressState, ToolActivity
from app.services.status_card import (
    CARD_CONTENT_MAX_BYTES,
    CARD_MAX_JSON_BYTES,
    build_interrupted_card,
    build_new_session_card,
    build_progress_card,
    build_result_card,
    split_markdown_chunks,
)


def test_progress_card_shows_latest_commentary() -> None:
    card = build_progress_card([f"步骤 {index}" for index in range(8)])

    assert card["schema"] == "2.0"
    assert card["header"]["template"] == "blue"  # type: ignore[index]
    details = card["body"]["elements"][1]["content"]  # type: ignore[index]
    assert "步骤 0" not in details
    assert "步骤 2" not in details
    assert "步骤 7" in details


def test_empty_progress_card_shows_preparing() -> None:
    card = build_progress_card([])

    focus = card["body"]["elements"][0]["columns"][0]["elements"][0]["content"]  # type: ignore[index]
    details = card["body"]["elements"][1]["content"]  # type: ignore[index]
    assert "处理中 · 已用时 00:00:00" in focus
    assert details == "任务已接收，正在准备执行步骤"
    assert "光速施工中..." not in details


def test_progress_card_formats_elapsed_time() -> None:
    card = build_progress_card([], elapsed_seconds=3661)

    focus = card["body"]["elements"][0]["columns"][0]["elements"][0]["content"]  # type: ignore[index]
    assert "处理中 · 已用时 01:01:01" in focus


def test_progress_card_has_bound_stop_button() -> None:
    card = build_progress_card([], request_message_id="om_request")

    button = card["body"]["elements"][-1]  # type: ignore[index]
    assert button == {
        "tag": "button",
        "element_id": "stop_task",
        "text": {"tag": "plain_text", "content": "停止"},
        "type": "danger",
        "size": "small",
        "behaviors": [
            {
                "type": "callback",
                "value": {
                    "action": "stop_codex",
                    "request_message_id": "om_request",
                },
            }
        ],
    }


def test_progress_card_stopping_state_hides_stop_button() -> None:
    card = build_progress_card(
        ["正在等待远程作业完成"],
        elapsed_seconds=45,
        request_message_id="om_request",
        stopping=True,
    )

    assert card["header"]["title"]["content"] == "Buddy 正在停止"  # type: ignore[index]
    assert card["header"]["template"] == "orange"  # type: ignore[index]
    assert card["header"]["text_tag_list"][0]["text"]["content"] == "停止中"  # type: ignore[index]
    elements = card["body"]["elements"]  # type: ignore[index]
    assert all(el.get("element_id") != "stop_task" for el in elements)
    assert "已收到停止请求" in elements[1]["content"]


def test_interrupted_card_replaces_stop_with_new_session_button() -> None:
    card = build_interrupted_card()

    assert card["header"]["title"]["content"] == "Buddy 已停止"  # type: ignore[index]
    elements = card["body"]["elements"]  # type: ignore[index]
    assert elements[0] == {"tag": "markdown", "content": "任务已中断。"}
    assert elements[1]["element_id"] == "new_session"
    assert elements[1]["behaviors"] == [
        {"type": "callback", "value": {"action": "reset_codex_session"}}
    ]


def test_result_card_has_confirmed_new_session_button() -> None:
    card = build_result_card("完成")

    button = card["body"]["elements"][-1]  # type: ignore[index]
    assert button["text"]["content"] == "开始新会话"
    assert button["type"] == "primary_filled"
    assert button["width"] == "fill"
    assert button["confirm"]["title"]["content"] == "开始新会话？"


def test_result_card_has_authorization_button() -> None:
    card = build_result_card(
        "缺少权限", "https://accounts.feishu.cn/authorize", "auth_123"
    )

    elements = card["body"]["elements"]  # type: ignore[index]
    assert elements[-3]["element_id"] == "authorize_user"
    assert elements[-2]["element_id"] == "complete_authorization"
    assert elements[-2]["behaviors"] == [
        {
            "type": "callback",
            "value": {"action": "complete_authorization", "authorization_id": "auth_123"},
        }
    ]
    assert elements[-3]["behaviors"] == [
        {"type": "open_url", "default_url": "https://accounts.feishu.cn/authorize"}
    ]


def test_new_session_card_has_no_action_button() -> None:
    card = build_new_session_card()

    assert card["header"]["title"]["content"] == "Buddy 新会话"  # type: ignore[index]
    assert card["body"]["elements"] == [  # type: ignore[index]
        {
            "tag": "markdown",
            "content": "上下文已清空，下一条消息将从全新会话开始。",
        }
    ]


def test_result_card_escapes_card_markup() -> None:
    card = build_result_card('完成 <at id="all"></at>')

    assert card["header"]["template"] == "green"  # type: ignore[index]
    elements = card["body"]["elements"]  # type: ignore[index]
    assert len(elements) == 2
    details = elements[0]["content"]
    assert details == '完成 &#60;at id="all"&#62;&#60;/at&#62;'


def test_result_card_preserves_angle_brackets_in_code_and_blockquotes() -> None:
    markdown = (
        "> 引用提示：loss < 0.36 且吞吐 > 4000\n"
        "行内代码：`<tool_call>`、`Step 50 -> 70`、`< 0.2%`、`>= 98.5%`\n"
        "代码内防注入：`<at id=\"all\"></at>`\n"
        "```bash\n"
        "export A=1 && B=2\n"
        "cat < in.txt > out.txt\n"
        "```\n"
        "普通正文：a < b 且 c > d，指向 A -> B\n"
        ">= 98.5% 行首比较不被误判为引用"
    )
    card = build_result_card(markdown)
    details = card["body"]["elements"][0]["content"]  # type: ignore[index]

    assert details.startswith("> 引用提示：loss &#60; 0.36 且吞吐 &#62; 4000\n")
    assert "`<tool_call>`、`Step 50 -> 70`、`< 0.2%`、`>= 98.5%`" in details
    assert "`<\u200bat id=\"all\"><\u200b/at>`" in details
    assert "export A=1 && B=2\ncat < in.txt > out.txt\n" in details
    assert "普通正文：a &#60; b 且 c &#62; d，指向 A -&#62; B" in details
    assert "\n&#62;= 98.5% 行首比较不被误判为引用" in details
    assert "&lt;" not in details
    assert "&gt;" not in details
    assert "&amp;" not in details


def test_result_card_preserves_angle_brackets_in_list_indented_and_quoted_fences() -> None:
    markdown = (
        "1. 列表缩进代码块（含空行）：\n"
        "    ```bash\n"
        "    echo a > b\n"
        "\n"
        "    if [[ $x > 0 && $y < 10 ]]; then echo \"ok -> done\"; fi\n"
        "    ```\n"
        "- 嵌套列表代码块：\n"
        "  - 子项：\n"
        "      ```python\n"
        "      def check(items: list[int]) -> bool:\n"
        "          return len(items) > 0\n"
        "\n"
        "      print(check([1]))\n"
        "      ```\n"
        "> 引用内代码块：\n"
        "> ```bash\n"
        "> cat < input.txt > output.txt\n"
        ">\n"
        "> echo done > /dev/null\n"
        "> ```"
    )
    card = build_result_card(markdown)
    details = card["body"]["elements"][0]["content"]  # type: ignore[index]

    assert (
        '    echo a > b\n\n    if [[ $x > 0 && $y < 10 ]]; then echo "ok -> done"; fi\n'
        in details
    )
    assert (
        "      def check(items: list[int]) -> bool:\n          return len(items) > 0\n"
        in details
    )
    assert "> cat < input.txt > output.txt\n>\n> echo done > /dev/null\n" in details
    assert "&#62;" not in details
    assert "&#60;" not in details
    assert "&gt;" not in details
    assert "&lt;" not in details


def test_result_card_labels_angle_wrapped_bare_feishu_url_not_code() -> None:
    card = build_result_card(
        "链接：<https://example.feishu.cn/wiki/abc123> 代码：`https://example.feishu.cn/wiki/raw`"
    )
    details = card["body"]["elements"][0]["content"]  # type: ignore[index]
    assert details == (
        "链接：&#60;[飞书文档](https://example.feishu.cn/wiki/abc123)&#62; "
        "代码：`https://example.feishu.cn/wiki/raw`"
    )


def test_result_card_preserves_titled_document_link() -> None:
    card = build_result_card("已创建：[项目方案](https://example.feishu.cn/docx/abc123)")

    details = card["body"]["elements"][0]["content"]  # type: ignore[index]
    assert details == "已创建：[项目方案](https://example.feishu.cn/docx/abc123)"


def test_result_card_labels_bare_feishu_document_link() -> None:
    card = build_result_card("https://example.feishu.cn/wiki/abc123")

    details = card["body"]["elements"][0]["content"]  # type: ignore[index]
    assert details == "[飞书文档](https://example.feishu.cn/wiki/abc123)"


def test_single_card_fits_up_to_card_byte_limit_without_splitting() -> None:
    # 7,000 Chinese chars (~21 KB UTF-8) exceeded the old 3,500-char limit,
    # but fits comfortably inside one Feishu 30 KB card even with tool panels and buttons.
    long_text = "这是一段完整的分析报告内容。\n" * 500
    assert len(long_text) == 7500

    chunks = split_markdown_chunks(long_text)
    assert chunks == [long_text]

    progress = ProgressState()
    for idx in range(5):
        progress.update(
            ToolActivity(
                item_id=f"call_{idx}",
                name="执行命令：pytest",
                status="completed",
                arguments="pytest -q",
                output="passed\n" * 40,
                exit_code=0,
                duration_ms=120,
            )
        )
    card = build_result_card(
        chunks[0],
        authorization_url="https://accounts.feishu.cn/authorize",
        authorization_id="auth_1",
        progress=progress,
        model_tag="Carbon (Medium)",
    )
    serialized = json.dumps(card, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(serialized) <= CARD_MAX_JSON_BYTES
    assert len(serialized) < 30_720


def test_split_markdown_chunks_splits_over_limit_and_stays_under_30kb() -> None:
    paragraph = "第{i}段：飞书卡片单卡总负载上限为30KB，超出后应自动分片发送而非截断。"
    full_text = "\n\n".join(paragraph.format(i=i) for i in range(1, 501))
    assert len(full_text) > 16_000

    chunks = split_markdown_chunks(full_text)
    assert len(chunks) >= 3

    for idx, chunk in enumerate(chunks, start=1):
        is_last = idx == len(chunks)
        card = build_result_card(
            chunk,
            chunk_index=idx,
            total_chunks=len(chunks),
            include_actions=is_last,
        )
        serialized = json.dumps(card, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert len(serialized) <= CARD_MAX_JSON_BYTES
        tag_text = card["header"]["text_tag_list"][0]["text"]["content"]  # type: ignore[index]
        assert tag_text == f"已完成 · {idx}/{len(chunks)}"
        element_ids = [el.get("element_id") for el in card["body"]["elements"]]  # type: ignore[index]
        if is_last:
            assert "new_session" in element_ids
        else:
            assert "new_session" not in element_ids

    reconstructed = "\n".join(chunks)
    assert "第1段：" in reconstructed
    assert "第500段：" in reconstructed
    assert "输出已截断" not in reconstructed


def test_split_markdown_chunks_closes_and_reopens_fenced_code_blocks() -> None:
    code_lines = [f"def func_{i}() -> int:\n    return {i}" for i in range(400)]
    markdown = "下面是完整代码：\n\n```python\n" + "\n".join(code_lines) + "\n```\n\n代码结束。"

    chunks = split_markdown_chunks(markdown, max_bytes=4000)
    assert len(chunks) >= 3
    # First chunk opens ```python and must auto-close with ```
    assert "```python\n" in chunks[0]
    assert chunks[0].rstrip().endswith("```")
    # Middle chunks must reopen ```python and auto-close with ```
    for middle in chunks[1:-1]:
        assert middle.startswith("```python\n")
        assert middle.rstrip().endswith("```")
    # Last chunk reopens ```python (if code spilled into it) and contains trailing text
    assert "代码结束。" in chunks[-1]
    for chunk in chunks:
        assert len(json.dumps(chunk, ensure_ascii=False).encode("utf-8")) <= 4000


def test_split_markdown_chunks_caps_at_max_chunks_with_overflow_notice() -> None:
    huge = ("超长日志输出行 " * 20 + "\n") * 500
    chunks = split_markdown_chunks(huge, max_bytes=CARD_CONTENT_MAX_BYTES, max_chunks=2)

    assert len(chunks) == 2
    assert chunks[-1].endswith("...[输出过长，后续内容已省略]")
    for chunk in chunks:
        card = build_result_card(chunk, chunk_index=1, total_chunks=2)
        serialized = json.dumps(card, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert len(serialized) <= CARD_MAX_JSON_BYTES
