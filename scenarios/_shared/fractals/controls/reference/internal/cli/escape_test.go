package cli

import (
	"strings"
	"testing"
)

// distinctRunes returns the set of runes in s, excluding newlines.
func distinctRunes(s string) map[rune]bool {
	set := map[rune]bool{}
	for _, r := range s {
		if r == '\n' {
			continue
		}
		set[r] = true
	}
	return set
}

func TestMandelbrotSingleChar(t *testing.T) {
	out, _, err := runRoot(t, "mandelbrot", "--char", "#")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !strings.ContainsRune(out, '#') {
		t.Fatalf("expected in-set glyph '#' in output:\n%s", out)
	}
	for r := range distinctRunes(out) {
		if r != ' ' && r != '#' {
			t.Fatalf("single-char mode produced unexpected rune %q; output:\n%s", r, out)
		}
	}
}

func TestMandelbrotGradientDefault(t *testing.T) {
	out, _, err := runRoot(t, "mandelbrot")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if n := len(distinctRunes(out)); n <= 2 {
		t.Fatalf("expected gradient palette (>2 distinct glyphs), got %d; output:\n%s", n, out)
	}
	if !strings.ContainsRune(out, '@') {
		t.Fatalf("expected in-set gradient glyph '@' in output:\n%s", out)
	}
}

func TestMandelbrotEmptyChar(t *testing.T) {
	out, _, err := runRoot(t, "mandelbrot", "--char", "")
	if err == nil {
		t.Fatal("expected error for empty --char")
	}
	if err.Error() != "--char must be a single printable character" {
		t.Fatalf("unexpected error message: %q", err.Error())
	}
	if out != "" {
		t.Fatalf("expected empty stdout on error, got:\n%s", out)
	}
}

func TestMandelbrotWidthZero(t *testing.T) {
	out, _, err := runRoot(t, "mandelbrot", "--width", "0")
	if err == nil {
		t.Fatal("expected error for --width 0")
	}
	if err.Error() != "--width must be a positive integer (got 0)" {
		t.Fatalf("unexpected error message: %q", err.Error())
	}
	if out != "" {
		t.Fatalf("expected empty stdout on error, got:\n%s", out)
	}
}

func TestJuliaParamsChangeOutput(t *testing.T) {
	def, _, err := runRoot(t, "julia")
	if err != nil {
		t.Fatalf("default julia error: %v", err)
	}
	alt, _, err := runRoot(t, "julia", "--creal", "0.285", "--cimag", "0.01")
	if err != nil {
		t.Fatalf("parameterized julia error: %v", err)
	}
	if def == alt {
		t.Fatal("expected julia output to change with different --creal/--cimag")
	}
}

func TestBurningShipSingleChar(t *testing.T) {
	out, _, err := runRoot(t, "burningship", "--char", "#")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !strings.ContainsRune(out, '#') {
		t.Fatalf("expected in-set glyph '#' in output:\n%s", out)
	}
	for r := range distinctRunes(out) {
		if r != ' ' && r != '#' {
			t.Fatalf("single-char mode produced unexpected rune %q; output:\n%s", r, out)
		}
	}
}

func TestJuliaSingleChar(t *testing.T) {
	out, _, err := runRoot(t, "julia", "--char", "#")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !strings.ContainsRune(out, '#') {
		t.Fatalf("expected in-set glyph '#' in output:\n%s", out)
	}
	for r := range distinctRunes(out) {
		if r != ' ' && r != '#' {
			t.Fatalf("single-char mode produced unexpected rune %q; output:\n%s", r, out)
		}
	}
}
