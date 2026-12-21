package newton

import (
	"strings"
	"testing"
)

// golden21 is the exact Generate(21, 21, 50) render. Row 0 is the top of the
// image. It was produced by running the Newton algorithm through plane.At; do
// not hand-edit. Note the embedded background space in row 10 (the origin).
var golden21 = []string{
	"+++++++++++++++.@....",
	"++++++++++++++.@+....",
	"++++++++++++++@@+....",
	"++++++++++++++@+.....",
	"++++++++++++.........",
	"+++++++++++++@+......",
	"++++++++++++@@.......",
	"+++++++++++.+........",
	"++++++++++@@@........",
	"@@++.++.@+.@.........",
	".......... ..........",
	"++@@.@@.+@.+.........",
	"@@@@@@@@@@+++........",
	"@@@@@@@@@@@.@........",
	"@@@@@@@@@@@@++.......",
	"@@@@@@@@@@@@@+@......",
	"@@@@@@@@@@@@.........",
	"@@@@@@@@@@@@@@+@.....",
	"@@@@@@@@@@@@@@++@....",
	"@@@@@@@@@@@@@@.+@....",
	"@@@@@@@@@@@@@@@.+....",
}

func TestGenerateGolden(t *testing.T) {
	got := Generate(21, 21, 50)
	if len(got) != len(golden21) {
		t.Fatalf("got %d rows, want %d", len(got), len(golden21))
	}
	for i := range golden21 {
		if got[i] != golden21[i] {
			t.Errorf("row %d:\n got %q\nwant %q", i, got[i], golden21[i])
		}
	}
}

func TestGenerateRowWidth(t *testing.T) {
	got := Generate(21, 21, 50)
	for i, row := range got {
		if n := len([]rune(row)); n != 21 {
			t.Errorf("row %d width = %d, want 21", i, n)
		}
	}
}

// The plane point (1.0, 0.0) is exactly root 0, whose glyph is '.'. In a 21×21
// render of the region [-2,2]×[-2,2] that point is cell (row 10, col 15).
func TestRootOneMapsToDot(t *testing.T) {
	got := Generate(21, 21, 50)
	if c := []rune(got[10])[15]; c != '.' {
		t.Errorf("cell (10,15) = %q, want '.'", c)
	}
}

// The origin (0,0) is cell (row 10, col 10). p'(0) = 0, so Newton's step is
// undefined there and the pixel stays background ' '.
func TestOriginIsBackground(t *testing.T) {
	got := Generate(21, 21, 50)
	if c := []rune(got[10])[10]; c != ' ' {
		t.Errorf("cell (10,10) = %q, want ' '", c)
	}
}

func TestAllThreeBasinsAppear(t *testing.T) {
	joined := strings.Join(Generate(21, 21, 50), "\n")
	for _, g := range []rune{'.', '+', '@'} {
		if !strings.ContainsRune(joined, g) {
			t.Errorf("glyph %q missing from render", g)
		}
	}
}
