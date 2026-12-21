def render_table(headers: list[str], rows: list[list[str]]) -> str:
    sep = ["---"] * len(headers)
    lines = [headers, sep, *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)
