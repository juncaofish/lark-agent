"""Normalize lark-cli rendered messages and Feishu JSON message bodies."""

import html
import json
import re

_IMAGE = re.compile(r"!\[[^\]\n]*\]\((img_[\w-]+)\)", re.ASCII)
_FILE = re.compile(r'<file\s+key="(file_[\w-]+)"(?:\s+name="([^"]*)")?\s*/>', re.ASCII)


def _render_post(post: dict) -> str:
    post = post.get("post", post)
    if not isinstance(post, dict):
        raise ValueError("invalid post")
    if "content" not in post:
        post = post.get("zh_cn") or next(
            (v for v in post.values() if isinstance(v, dict) and "content" in v), {}
        )
    if not isinstance(post, dict) or not isinstance(post.get("content"), list):
        raise ValueError("missing post content")
    lines = [str(post.get("title") or "")]
    for row in post["content"]:
        if not isinstance(row, list):
            raise ValueError("invalid post row")
        parts = []
        for item in row:
            if not isinstance(item, dict):
                raise ValueError("invalid post item")
            tag = item.get("tag")
            if tag in {"img", "file"}:
                parts.append(_render_resource(item, tag))
            elif tag == "a":
                parts.append(f"[{item.get('text', '')}]({item.get('href', '')})")
            elif tag == "at":
                parts.append("@" + str(item.get("user_name") or item.get("user_id", "")))
            else:
                parts.append(str(item.get("text") or item.get("content") or ""))
        lines.append("".join(parts))
    return "\n".join(lines).strip()


def _render_resource(body: dict, tag: str) -> str:
    if tag == "img":
        key = body.get("image_key")
        if isinstance(key, str) and re.fullmatch(r"img_[\w-]+", key, re.ASCII):
            return f"![Image]({key})"
    else:
        key = body.get("file_key")
        if isinstance(key, str) and re.fullmatch(r"file_[\w-]+", key, re.ASCII):
            name = html.escape(str(body.get("file_name") or ""))
            return f'<file key="{key}" name="{name}"/>'
    raise ValueError("invalid resource key")


def parse_attachments(kind: str, content: str) -> tuple[str, list[str], dict[str, str]]:
    text = content.strip()
    if text.startswith("{"):
        try:
            body = json.loads(text)
        except json.JSONDecodeError:
            body = None
        if isinstance(body, dict):
            if kind == "post":
                text = _render_post(body)
            else:
                text = _render_resource(body, "img" if kind == "image" else "file")
    if kind == "image" and re.fullmatch(r"img_[\w-]+", text, re.ASCII):
        text = f"![Image]({text})"
    if kind == "file" and re.fullmatch(r"file_[\w-]+", text, re.ASCII):
        text = f'<file key="{text}"/>'
    images = list(dict.fromkeys(_IMAGE.findall(text))) if kind != "file" else []
    files = {k: html.unescape(v) for k, v in _FILE.findall(text)} if kind != "image" else {}
    if not text or (kind == "file" and not files) or (kind == "image" and not images):
        raise ValueError("missing message resource")
    return text, images, files
