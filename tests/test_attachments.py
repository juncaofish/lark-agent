import pytest

from app.models import MessageEvent
from app.services.attachments import parse_attachments


def test_raw_rich_post_preserves_reading_order_and_deduplicates():
    post = {
        "title": "比较",
        "content": [
            [{"tag": "text", "text": "先看"}, {"tag": "img", "image_key": "img_b"}],
            [{"tag": "img", "image_key": "img_a"}, {"tag": "img", "image_key": "img_b"}],
            [{"tag": "a", "text": "参考", "href": "https://example.org"}],
        ],
    }
    event = MessageEvent.from_dict(
        dict(
            message_id="a",
            sender_id="s",
            chat_id="c",
            chat_type="p2p",
            message_type="post",
            content={"zh_cn": post},
        )
    )
    text, images, files = parse_attachments(event.message_type, event.content)
    assert (
        text
        == "比较\n先看![Image](img_b)\n![Image](img_a)![Image](img_b)\n[参考](https://example.org)"
    )
    assert images == ["img_b", "img_a"]
    assert not files


def test_resource_keys_only_in_attachment_markers():
    assert parse_attachments("post", "讨论 img_abc 和 file_xyz")[1:] == ([], {})
    assert parse_attachments("file", '{"file_key":"file_1","file_name":"A&B"}')[2] == {
        "file_1": "A&B"
    }
    assert parse_attachments("image", '{"image_key":"img_1"}')[1] == ["img_1"]
    with pytest.raises(ValueError):
        parse_attachments("file", '<file key="../../bad"/>')
