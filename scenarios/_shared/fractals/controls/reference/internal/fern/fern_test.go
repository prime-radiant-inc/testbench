package fern

import (
	"flag"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

var update = flag.Bool("update", false, "update golden files")

func TestGenerateGolden(t *testing.T) {
	rows := Generate(20, 20, 5000, 1, '*')
	got := strings.Join(rows, "\n") + "\n"
	path := filepath.Join("testdata", "fern_small.golden")
	if *update {
		if err := os.MkdirAll("testdata", 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(got), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read golden (run once with -update): %v", err)
	}
	if got != string(want) {
		t.Errorf("golden mismatch:\n got:\n%s\nwant:\n%s", got, want)
	}
}

func TestGenerateDeterministic(t *testing.T) {
	a := strings.Join(Generate(40, 50, 50000, 1, '*'), "\n")
	b := strings.Join(Generate(40, 50, 50000, 1, '*'), "\n")
	if a != b {
		t.Fatal("same seed produced different output")
	}
}

func TestGenerateSeedSensitive(t *testing.T) {
	a := strings.Join(Generate(40, 50, 50000, 1, '*'), "\n")
	b := strings.Join(Generate(40, 50, 50000, 2, '*'), "\n")
	if a == b {
		t.Fatal("different seeds produced identical output; --seed not wired in")
	}
}

func TestGenerateStemCellMarked(t *testing.T) {
	rows := Generate(40, 50, 50000, 1, '*')
	bottom := []rune(rows[len(rows)-1])
	const centerCol = 20
	if bottom[centerCol] != '*' {
		t.Fatalf("expected stem cell marked at bottom row col %d, got %q in %q",
			centerCol, bottom[centerCol], string(bottom))
	}
}

func TestGenerateCharSubstitution(t *testing.T) {
	star := Generate(40, 50, 50000, 1, '*')
	hash := Generate(40, 50, 50000, 1, '#')
	for i := range star {
		want := strings.ReplaceAll(star[i], "*", "#")
		if hash[i] != want {
			t.Fatalf("row %d: char substitution mismatch\n got: %q\nwant: %q", i, hash[i], want)
		}
	}
}

func TestGenerateRowWidths(t *testing.T) {
	const w, h = 40, 50
	rows := Generate(w, h, 50000, 1, '*')
	if len(rows) != h {
		t.Fatalf("expected %d rows, got %d", h, len(rows))
	}
	for i, r := range rows {
		if got := len([]rune(r)); got != w {
			t.Errorf("row %d: expected width %d runes, got %d", i, w, got)
		}
	}
}
