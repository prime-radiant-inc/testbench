package cli

import (
	"strings"
	"testing"
)

func TestNewtonDefaultRowCount(t *testing.T) {
	out, _, err := runRoot(t, "newton")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	lines := strings.Split(strings.TrimRight(out, "\n"), "\n")
	if len(lines) != 24 {
		t.Fatalf("expected 24 rows at default height, got %d; output:\n%s", len(lines), out)
	}
}

func TestNewtonIterationsZero(t *testing.T) {
	out, _, err := runRoot(t, "newton", "--iterations", "0")
	if err == nil {
		t.Fatal("expected error for --iterations 0")
	}
	if err.Error() != "--iterations must be a positive integer (got 0)" {
		t.Fatalf("unexpected error message: %q", err.Error())
	}
	if out != "" {
		t.Fatalf("expected empty stdout on error, got:\n%s", out)
	}
}

func TestNewtonRejectsCharFlag(t *testing.T) {
	out, _, err := runRoot(t, "newton", "--char", "x")
	if err == nil {
		t.Fatal("expected unknown-flag error for newton --char")
	}
	if !strings.Contains(err.Error(), "unknown flag") {
		t.Fatalf("expected unknown-flag error, got: %v", err)
	}
	if out != "" {
		t.Fatalf("expected empty stdout on error, got:\n%s", out)
	}
}
