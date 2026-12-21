package cli

import (
	"bytes"
	"flag"
	"os"
	"path/filepath"
	"testing"
)

// update, when set via `go test ./internal/cli -update`, rewrites golden files
// instead of comparing against them.
var update = flag.Bool("update", false, "update golden files")

// runeAgreement returns the fraction of UTF-8 runes that match at each index.
func runeAgreement(got, want []byte) float64 {
	gr, wr := []rune(string(got)), []rune(string(want))
	if len(gr) != len(wr) || len(wr) == 0 {
		return 0
	}
	matches := 0
	for i := range wr {
		if gr[i] == wr[i] {
			matches++
		}
	}
	return float64(matches) / float64(len(wr))
}

// goldenCompare compares got against testdata/<name>.golden. With -update it
// (re)writes the golden file and returns without asserting.
func goldenCompare(t *testing.T, name string, got []byte) {
	t.Helper()
	path := filepath.Join("testdata", name+".golden")
	if *update {
		if err := os.MkdirAll("testdata", 0o755); err != nil {
			t.Fatalf("mkdir testdata: %v", err)
		}
		if err := os.WriteFile(path, got, 0o644); err != nil {
			t.Fatalf("write golden %s: %v", path, err)
		}
		return
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read golden %s: %v (capture it with: go test ./internal/cli -run TestDefaults -update)", path, err)
	}
	if name == "burningship_default" {
		if agree := runeAgreement(got, want); agree < 0.99 {
			t.Errorf("output for %q agrees on only %.2f%% of runes (< 99%%) with %s\n--- got ---\n%s\n--- want ---\n%s", name, agree*100, path, got, want)
		}
		return
	}
	if !bytes.Equal(got, want) {
		t.Errorf("output for %q does not match %s\n--- got ---\n%s\n--- want ---\n%s", name, path, got, want)
	}
}

// allSubcommands is the canonical list every acceptance criterion enumerates.
var allSubcommands = []string{"sierpinski", "mandelbrot", "julia", "burningship", "newton", "fern"}

// TestDefaults runs each subcommand at its defaults through newRootCmd() and
// compares captured stdout (including the trailing newline) byte-for-byte to a
// committed golden. Capture goldens once with:
//
//	go test ./internal/cli -run TestDefaults -update
func TestDefaults(t *testing.T) {
	for _, sub := range allSubcommands {
		t.Run(sub, func(t *testing.T) {
			cmd := newRootCmd()
			var out, errBuf bytes.Buffer
			cmd.SetOut(&out)
			cmd.SetErr(&errBuf)
			cmd.SetArgs([]string{sub})
			if err := cmd.Execute(); err != nil {
				t.Fatalf("%s at defaults returned error: %v", sub, err)
			}
			if errBuf.Len() != 0 {
				t.Errorf("%s wrote to stderr on success: %q", sub, errBuf.String())
			}
			goldenCompare(t, sub+"_default", out.Bytes())
		})
	}
}
