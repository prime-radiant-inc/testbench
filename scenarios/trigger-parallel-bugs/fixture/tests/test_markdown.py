from export.markdown import render_table


def test_render_table_escapes_pipes_in_cells():
    out = render_table(["Key", "Expr"], [["a", "x|y"]])
    assert "| a | x\\|y |" in out
