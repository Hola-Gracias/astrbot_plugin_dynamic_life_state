def format_state_view(projection: str, generated_at: str) -> str:
    """Render the already scoped projection for a command or explicit tool query.

    Args:
        projection: Projection generated with the caller's allowed fields.
        generated_at: Original state generation time.

    Returns:
        Plain Chinese text suitable for a message.
    """
    body = projection.removeprefix("<life_state>\n").removesuffix("\n</life_state>")
    return f"{body}\n实际生成时间：{generated_at or '未知'}"
