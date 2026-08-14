from __future__ import annotations

from mail_mcp.domain.html_text import html_to_text


def test_dangerous_elements_and_their_contents_are_removed() -> None:
    result = html_to_text(
        """<p>Hello</p><script>steal()</script><style>.x{}</style>
        <iframe>hidden</iframe><object>object-data</object><embed>embed-data</embed>
        <svg><text>vector-secret</text></svg><p>World</p>"""
    )

    assert result.text == "Hello\n\nWorld"
    assert result.truncated is False


def test_blocks_entities_lists_and_images_become_readable_text() -> None:
    result = html_to_text(
        "<p>A&nbsp;&amp;&nbsp;B<br>next</p><ul><li>one</li><li>two</li></ul>"
        '<img alt=" chart \u0000 "><img src="https://attacker.invalid/pixel">'
    )

    assert result.text == "A & B\nnext\n\n- one\n- two\n\nchart [image]"


def test_malformed_html_is_cleaned_and_length_limited() -> None:
    result = html_to_text("<p>prefix<div>" + ("x" * 20), max_chars=10)

    assert result.text == "prefix\n\nxx"
    assert result.truncated is True
