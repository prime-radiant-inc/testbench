package sierpinski

import (
	"strings"
	"testing"
)

// joinGen renders Generate's rows into a single newline-joined string for
// byte-exact comparison against an inline golden.
func joinGen(size, depth int, char rune) string {
	return strings.Join(Generate(size, depth, char), "\n")
}

func TestSize4Depth0Solid(t *testing.T) {
	want := "" +
		"   *\n" +
		"  * *\n" +
		" * * *\n" +
		"* * * *"
	if got := joinGen(4, 0, '*'); got != want {
		t.Errorf("Generate(4, 0, '*') mismatch:\ngot:\n%s\nwant:\n%s", got, want)
	}
}

func TestSize4Depth1(t *testing.T) {
	want := "" +
		"   *\n" +
		"  * *\n" +
		" *   *\n" +
		"* * * *"
	if got := joinGen(4, 1, '*'); got != want {
		t.Errorf("Generate(4, 1, '*') mismatch:\ngot:\n%s\nwant:\n%s", got, want)
	}
}

func TestSize8Depth3(t *testing.T) {
	want := "" +
		"       *\n" +
		"      * *\n" +
		"     *   *\n" +
		"    * * * *\n" +
		"   *       *\n" +
		"  * *     * *\n" +
		" *   *   *   *\n" +
		"* * * * * * * *"
	if got := joinGen(8, 3, '*'); got != want {
		t.Errorf("Generate(8, 3, '*') mismatch:\ngot:\n%s\nwant:\n%s", got, want)
	}
}

// At size 4 the depth cap is 1, so the default depth 5 collapses to depth 1.
// This also exercises the --char substitution.
func TestSize4CharHashEqualsDepth1(t *testing.T) {
	want := "" +
		"   #\n" +
		"  # #\n" +
		" #   #\n" +
		"# # # #"
	if got := joinGen(4, 5, '#'); got != want {
		t.Errorf("Generate(4, 5, '#') mismatch:\ngot:\n%s\nwant:\n%s", got, want)
	}
}

// Non-power-of-two size still renders a valid, correctly centered triangle.
func TestSize5Depth1CenteringAndWidth(t *testing.T) {
	rows := Generate(5, 1, '*')
	if len(rows) != 5 {
		t.Fatalf("Generate(5, 1, '*') returned %d rows, want 5", len(rows))
	}
	for r, row := range rows {
		wantLeading := 5 - 1 - r
		gotLeading := len(row) - len(strings.TrimLeft(row, " "))
		if gotLeading != wantLeading {
			t.Errorf("row %d: leading spaces = %d, want %d (row %q)", r, gotLeading, wantLeading, row)
		}
	}
	if w := len(rows[len(rows)-1]); w != 2*5-1 {
		t.Errorf("base row width = %d, want %d", w, 2*5-1)
	}
}

func TestBaseRowWidth(t *testing.T) {
	for _, size := range []int{1, 4, 8, 16, 32} {
		rows := Generate(size, 5, '*')
		want := 2*size - 1
		if got := len(rows[len(rows)-1]); got != want {
			t.Errorf("size %d: base row width = %d, want %d", size, got, want)
		}
	}
}

// The depth cap is a no-op past ceil(log2(size))-1: for size 16 that cap is 3,
// so depth 3, 4, and 100 must all produce identical output.
func TestDepthCapNoOp(t *testing.T) {
	d3 := joinGen(16, 3, '*')
	d4 := joinGen(16, 4, '*')
	d100 := joinGen(16, 100, '*')
	if d3 != d4 {
		t.Errorf("Generate(16, 3) != Generate(16, 4):\nd3:\n%s\nd4:\n%s", d3, d4)
	}
	if d4 != d100 {
		t.Errorf("Generate(16, 4) != Generate(16, 100):\nd4:\n%s\nd100:\n%s", d4, d100)
	}
}
