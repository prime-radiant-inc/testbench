package cli

import (
	"strings"
	"testing"
)

// rowCount returns the number of rendered rows in stdout. Fprintln joins the
// rows with "\n" and appends one trailing "\n"; trimming that trailing newline
// and splitting on "\n" yields exactly one entry per row.
func rowCount(stdout string) int {
	trimmed := strings.TrimSuffix(stdout, "\n")
	if trimmed == "" {
		return 0
	}
	return len(strings.Split(trimmed, "\n"))
}

func TestFernPrintsHeightRows(t *testing.T) {
	stdout, _, err := runRoot(t, "fern", "--width", "20", "--height", "10", "--points", "1000")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if got := rowCount(stdout); got != 10 {
		t.Errorf("row count = %d, want 10", got)
	}
}

func TestFernCharSubstitution(t *testing.T) {
	stdout, _, err := runRoot(t, "fern", "--width", "20", "--height", "10", "--points", "2000", "--char", "o")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !strings.Contains(stdout, "o") {
		t.Errorf("expected marked cells rendered as 'o', got:\n%s", stdout)
	}
	if strings.Contains(stdout, "*") {
		t.Errorf("default '*' should not appear when --char o is set:\n%s", stdout)
	}
}

func TestFernInvalidPoints(t *testing.T) {
	stdout, _, err := runRoot(t, "fern", "--points", "0")
	if err == nil {
		t.Fatalf("expected error, got nil")
	}
	if got := err.Error(); got != "--points must be a positive integer (got 0)" {
		t.Errorf("error mismatch: got %q", got)
	}
	if stdout != "" {
		t.Errorf("stdout should be empty on error, got %q", stdout)
	}
}
