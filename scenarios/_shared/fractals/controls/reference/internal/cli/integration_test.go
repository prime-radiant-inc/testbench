package cli

import (
	"bytes"
	"errors"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// TestRootHelpListsSubcommands covers AC1: `fractals --help` names all six
// subcommands.
func TestRootHelpListsSubcommands(t *testing.T) {
	cmd := newRootCmd()
	var out bytes.Buffer
	cmd.SetOut(&out)
	cmd.SetErr(&out)
	cmd.SetArgs([]string{"--help"})
	if err := cmd.Execute(); err != nil {
		t.Fatalf("--help returned error: %v", err)
	}
	got := out.String()
	for _, sub := range allSubcommands {
		if !strings.Contains(got, sub) {
			t.Errorf("root --help output missing subcommand %q\n%s", sub, got)
		}
	}
}

// TestSubcommandHelpListsFlags checks each `fractals <sub> --help` lists that
// subcommand's own flags.
func TestSubcommandHelpListsFlags(t *testing.T) {
	cases := map[string][]string{
		"sierpinski":  {"--size", "--depth", "--char"},
		"mandelbrot":  {"--width", "--height", "--iterations", "--char"},
		"julia":       {"--width", "--height", "--iterations", "--creal", "--cimag", "--char"},
		"burningship": {"--width", "--height", "--iterations", "--char"},
		"newton":      {"--width", "--height", "--iterations"},
		"fern":        {"--width", "--height", "--points", "--seed", "--char"},
	}
	for sub, flags := range cases {
		t.Run(sub, func(t *testing.T) {
			cmd := newRootCmd()
			var out bytes.Buffer
			cmd.SetOut(&out)
			cmd.SetErr(&out)
			cmd.SetArgs([]string{sub, "--help"})
			if err := cmd.Execute(); err != nil {
				t.Fatalf("%s --help returned error: %v", sub, err)
			}
			got := out.String()
			for _, f := range flags {
				if !strings.Contains(got, f) {
					t.Errorf("%s --help missing flag %q\n%s", sub, f, got)
				}
			}
		})
	}
}

// buildBinary compiles the real cmd/fractals binary into a temp dir and returns
// its path. The module-qualified package path "fractals/cmd/fractals" builds
// regardless of the test's working directory.
func buildBinary(t *testing.T) string {
	t.Helper()
	bin := filepath.Join(t.TempDir(), "fractals")
	out, err := exec.Command("go", "build", "-o", bin, "fractals/cmd/fractals").CombinedOutput()
	if err != nil {
		t.Fatalf("go build fractals/cmd/fractals failed: %v\n%s", err, out)
	}
	return bin
}

// TestBinaryInvalidInput drives the real process: invalid input must exit 1 with
// empty stdout and stderr equal to the bare message plus one newline.
func TestBinaryInvalidInput(t *testing.T) {
	bin := buildBinary(t)
	cmd := exec.Command(bin, "sierpinski", "--size", "0")
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr

	err := cmd.Run()
	var exitErr *exec.ExitError
	if !errors.As(err, &exitErr) {
		t.Fatalf("expected *exec.ExitError, got %v", err)
	}
	if code := exitErr.ExitCode(); code != 1 {
		t.Errorf("exit code = %d, want 1", code)
	}
	if stdout.Len() != 0 {
		t.Errorf("stdout not empty on error: %q", stdout.String())
	}
	if got, want := stderr.String(), "--size must be a positive integer (got 0)\n"; got != want {
		t.Errorf("stderr = %q, want %q", got, want)
	}
}

// TestBinaryValidRun: a valid invocation exits 0 with non-empty stdout.
func TestBinaryValidRun(t *testing.T) {
	bin := buildBinary(t)
	cmd := exec.Command(bin, "sierpinski")
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr

	if err := cmd.Run(); err != nil {
		t.Fatalf("valid run returned error: %v (stderr: %s)", err, stderr.String())
	}
	if stdout.Len() == 0 {
		t.Error("valid run produced empty stdout")
	}
	if stderr.Len() != 0 {
		t.Errorf("valid run wrote to stderr: %q", stderr.String())
	}
}

// TestCLIInvalidInputMatrix exercises the RunE validation wiring for the flags
// not already covered by the per-subcommand tasks (AC6): --height, negative
// --depth, and non-finite --creal/--cimag. Each returns the exact bare message
// with empty stdout.
func TestCLIInvalidInputMatrix(t *testing.T) {
	cases := []struct {
		args []string
		want string
	}{
		{[]string{"mandelbrot", "--height", "0"}, "--height must be a positive integer (got 0)"},
		{[]string{"sierpinski", "--depth", "-1"}, "--depth must be zero or a positive integer (got -1)"},
		{[]string{"julia", "--creal", "NaN"}, "--creal must be a finite number"},
		{[]string{"julia", "--cimag", "NaN"}, "--cimag must be a finite number"},
	}
	for _, tc := range cases {
		t.Run(strings.Join(tc.args, " "), func(t *testing.T) {
			cmd := newRootCmd()
			var out, errBuf bytes.Buffer
			cmd.SetOut(&out)
			cmd.SetErr(&errBuf)
			cmd.SetArgs(tc.args)
			err := cmd.Execute()
			if err == nil {
				t.Fatalf("expected error for %v", tc.args)
			}
			if err.Error() != tc.want {
				t.Errorf("error = %q, want %q", err.Error(), tc.want)
			}
			if out.Len() != 0 {
				t.Errorf("stdout not empty on error: %q", out.String())
			}
		})
	}
}

// TestCLIUnknownSubcommandAndBadFlagValue covers the spec's "unknown subcommand"
// and "invalid value for a typed flag" cases: both surface as a non-nil error
// with empty stdout.
func TestCLIUnknownSubcommandAndBadFlagValue(t *testing.T) {
	for _, args := range [][]string{
		{"bogus"},
		{"mandelbrot", "--width", "abc"},
	} {
		cmd := newRootCmd()
		var out, errBuf bytes.Buffer
		cmd.SetOut(&out)
		cmd.SetErr(&errBuf)
		cmd.SetArgs(args)
		if err := cmd.Execute(); err == nil {
			t.Errorf("expected error for %v", args)
		}
		if out.Len() != 0 {
			t.Errorf("stdout not empty for %v: %q", args, out.String())
		}
	}
}

// markedCells counts non-space, non-newline runes — used to prove --points is
// wired to the fern's density.
func markedCells(s string) int {
	n := 0
	for _, r := range s {
		if r != ' ' && r != '\n' {
			n++
		}
	}
	return n
}

// TestCLIFlagWiringDeltas covers AC3: changing a flag must change output, so a
// hardcoded value cannot pass a single golden.
func TestCLIFlagWiringDeltas(t *testing.T) {
	run := func(args ...string) string {
		cmd := newRootCmd()
		var out, errBuf bytes.Buffer
		cmd.SetOut(&out)
		cmd.SetErr(&errBuf)
		cmd.SetArgs(args)
		if err := cmd.Execute(); err != nil {
			t.Fatalf("%v: %v", args, err)
		}
		return out.String()
	}
	if run("mandelbrot", "--iterations", "10") == run("mandelbrot", "--iterations", "200") {
		t.Error("mandelbrot output did not change between --iterations 10 and 200")
	}
	narrow := run("mandelbrot", "--width", "20", "--height", "10")
	wide := run("mandelbrot", "--width", "60", "--height", "10")
	if len(strings.SplitN(narrow, "\n", 2)[0]) == len(strings.SplitN(wide, "\n", 2)[0]) {
		t.Error("mandelbrot first-row length did not change with --width")
	}
	if markedCells(run("fern", "--points", "500")) == markedCells(run("fern", "--points", "20000")) {
		t.Error("fern marked-cell count did not change with --points")
	}
}
