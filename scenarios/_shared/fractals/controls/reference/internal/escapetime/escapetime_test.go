package escapetime

import (
	"math"
	"testing"

	"fractals/internal/plane"
)

// gradient is the 10-rune default palette used by the escape-time fractals.
var gradient = []rune(" .:-=+*#%@")

// twoRune is the single-char-mode palette: exterior blank, interior glyph.
var twoRune = []rune{' ', '#'}

// testRegion is arbitrary; constStep ignores the point, so its value only
// exercises plane.At without affecting the mapping under test.
var testRegion = plane.Region{XMin: -2, XMax: 1, YMin: -1, YMax: 1}

// constStep returns the same (count, escaped) for every pixel, so the whole
// grid maps to one palette rune. That isolates the index math from geometry.
func constStep(count int, escaped bool) Step {
	return func(cx, cy float64) (int, bool) { return count, escaped }
}

func assertRows(t *testing.T, got, want []string) {
	t.Helper()
	if len(got) != len(want) {
		t.Fatalf("row count = %d, want %d (got %#v)", len(got), len(want), got)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("row %d = %q, want %q", i, got[i], want[i])
		}
	}
}

// In-set points (escaped == false) must map to the LAST palette rune.
func TestRenderInSetMapsToLastGlyph(t *testing.T) {
	got := Render(3, 2, 10, testRegion, gradient, constStep(0, false))
	assertRows(t, got, []string{"@@@", "@@@"})

	got2 := Render(3, 2, 10, testRegion, twoRune, constStep(0, false))
	assertRows(t, got2, []string{"###", "###"})
}

// Guards the sentinel-collision fix: an escape at the final iteration
// (count == maxIter-1) must land BELOW the in-set glyph, never on it.
func TestRenderLastIterationEscapeNeverInSet(t *testing.T) {
	got := Render(4, 1, 10, testRegion, gradient, constStep(9, true))
	assertRows(t, got, []string{"%%%%"})
	if got[0][0] == byte('@') {
		t.Fatalf("last-iteration escape mapped to in-set glyph '@'")
	}

	got2 := Render(4, 1, 10, testRegion, twoRune, constStep(9, true))
	assertRows(t, got2, []string{"    "})
	if got2[0][0] == byte('#') {
		t.Fatalf("last-iteration escape mapped to in-set glyph '#'")
	}
}

// Guards the float-division fix: a mid-range escape count must map to a MIDDLE
// index. Under Go integer division float64(5)/float64(10) would be 5/10 == 0,
// collapsing every escaped point to index 0 (' '). The float formula gives '='.
func TestRenderMidRangeUsesFloatDivision(t *testing.T) {
	got := Render(3, 1, 10, testRegion, gradient, constStep(5, true))
	assertRows(t, got, []string{"==="})
	if got[0][0] == byte(gradient[0]) {
		t.Fatalf("mid-range escape collapsed to index 0 (integer division bug)")
	}
}

// Every output row must be exactly width runes, for both palettes and several
// sizes, whether the constant step reports in-set or escaped.
func TestRenderRowWidth(t *testing.T) {
	cases := []struct {
		width, height int
		palette       []rune
		step          Step
	}{
		{1, 1, gradient, constStep(0, false)},
		{5, 3, gradient, constStep(9, true)},
		{8, 2, twoRune, constStep(5, true)},
		{10, 4, twoRune, constStep(0, false)},
	}
	for _, c := range cases {
		rows := Render(c.width, c.height, 10, testRegion, c.palette, c.step)
		if len(rows) != c.height {
			t.Fatalf("height = %d, want %d", len(rows), c.height)
		}
		for i, r := range rows {
			if n := len([]rune(r)); n != c.width {
				t.Errorf("row %d width = %d, want %d (row=%q)", i, n, c.width, r)
			}
		}
	}
}

func TestMandelbrotGolden(t *testing.T) {
	palette := []rune(" .:-=+*#%@")
	got := Mandelbrot(21, 11, 50, palette)
	want := []string{
		"              .      ",
		"             @@      ",
		"           :=@@@:    ",
		"       ....@@@@@@.   ",
		"       .@@:@@@@@@    ",
		"   @@@@@@@@@@@@@.    ",
		"       .@@:@@@@@@    ",
		"       ....@@@@@@.   ",
		"           :=@@@:    ",
		"             @@      ",
		"              .      ",
	}
	if len(got) != len(want) {
		t.Fatalf("got %d rows, want %d", len(got), len(want))
	}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("row %d:\n got %q\nwant %q", i, got[i], want[i])
		}
	}
	for i, row := range got {
		if w := len([]rune(row)); w != 21 {
			t.Errorf("row %d width = %d, want 21", i, w)
		}
	}
}

// The point (-0.5, 0) is deep inside the Mandelbrot set, so the grid cell
// nearest it must be in-set and paint the last palette rune '@'.
func TestMandelbrotInSetCellIsAt(t *testing.T) {
	palette := []rune(" .:-=+*#%@")
	width, height := 21, 11
	region := plane.Region{XMin: -2.5, XMax: 1.0, YMin: -1.0, YMax: 1.0}
	bestI, bestJ, best := 0, 0, math.Inf(1)
	for i := 0; i < height; i++ {
		for j := 0; j < width; j++ {
			cx, cy := region.At(i, j, width, height)
			if d := (cx+0.5)*(cx+0.5) + cy*cy; d < best {
				best, bestI, bestJ = d, i, j
			}
		}
	}
	got := Mandelbrot(width, height, 50, palette)
	if c := []rune(got[bestI])[bestJ]; c != '@' {
		t.Errorf("cell nearest (-0.5,0) at (%d,%d) = %q, want '@'", bestI, bestJ, c)
	}
}

func TestJuliaGolden(t *testing.T) {
	palette := []rune(" .:-=+*#%@")
	got := Julia(21, 11, 50, -0.8, 0.156, palette)
	want := []string{
		"                     ",
		"                     ",
		"                     ",
		"        ..+.         ",
		"   @@+.#*#@@=  .@    ",
		" +@-@-=#:*@*:#=-@-@+ ",
		"    @.  =@@#*#.+@@   ",
		"         .+..        ",
		"                     ",
		"                     ",
		"                     ",
	}
	if len(got) != len(want) {
		t.Fatalf("got %d rows, want %d", len(got), len(want))
	}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("row %d:\n got %q\nwant %q", i, got[i], want[i])
		}
	}
	for i, row := range got {
		if w := len([]rune(row)); w != 21 {
			t.Errorf("row %d width = %d, want 21", i, w)
		}
	}

	// A different c must produce a different set.
	other := Julia(21, 11, 50, 0.285, 0.01, palette)
	same := len(other) == len(got)
	if same {
		for i := range got {
			if other[i] != got[i] {
				same = false
				break
			}
		}
	}
	if same {
		t.Errorf("Julia output did not change when c changed from (-0.8,0.156) to (0.285,0.01)")
	}
}

func TestBurningShipGolden(t *testing.T) {
	palette := []rune(" .:-=+*#%@")
	got := BurningShip(21, 11, 50, palette)
	// Conjugate orientation (cy negated): removing that step changes these
	// bytes, so this golden guards the vertical-mirror line in BurningShip.
	want := []string{
		"                     ",
		"          :      @@@@",
		"        #@=%@@@@@@@@@",
		"        =@@@@@@@@@@@=",
		"       +@@@@@@@@@@@@.",
		"     *@@@@@@@@@@@@@. ",
		"     @@@@@@@@@@@@@@. ",
		"  @+@@@@@@@@@@@@@@@. ",
		"        .....:@@@@@@ ",
		"              ..-@@@ ",
		"                 ..  ",
	}
	if len(got) != len(want) {
		t.Fatalf("got %d rows, want %d", len(got), len(want))
	}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("row %d:\n got %q\nwant %q", i, got[i], want[i])
		}
	}
	for i, row := range got {
		if w := len([]rune(row)); w != 21 {
			t.Errorf("row %d width = %d, want 21", i, w)
		}
	}
}
