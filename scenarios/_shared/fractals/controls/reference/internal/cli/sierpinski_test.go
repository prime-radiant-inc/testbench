package cli

import (
	"bytes"
	"strings"
	"testing"
)

// runRoot drives newRootCmd() the way the spec prescribes: SetArgs / SetOut /
// SetErr, then Execute(). Because the root command sets SilenceUsage and
// SilenceErrors, cobra writes nothing to stderr and nothing to stdout when a
// RunE returns an error, so an error case leaves stdout empty.
func runRoot(t *testing.T, args ...string) (stdout, stderr string, err error) {
	t.Helper()
	cmd := newRootCmd()
	var out, errBuf bytes.Buffer
	cmd.SetOut(&out)
	cmd.SetErr(&errBuf)
	cmd.SetArgs(args)
	err = cmd.Execute()
	return out.String(), errBuf.String(), err
}

func TestSierpinskiGolden(t *testing.T) {
	stdout, _, err := runRoot(t, "sierpinski", "--size", "4", "--depth", "1")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	want := "   *\n  * *\n *   *\n* * * *\n"
	if stdout != want {
		t.Errorf("stdout mismatch\n got: %q\nwant: %q", stdout, want)
	}
}

func TestSierpinskiInvalidSize(t *testing.T) {
	stdout, _, err := runRoot(t, "sierpinski", "--size", "0")
	if err == nil {
		t.Fatalf("expected error, got nil")
	}
	if got := err.Error(); got != "--size must be a positive integer (got 0)" {
		t.Errorf("error mismatch: got %q", got)
	}
	if stdout != "" {
		t.Errorf("stdout should be empty on error, got %q", stdout)
	}
}

func TestRootHelpListsSierpinski(t *testing.T) {
	stdout, _, err := runRoot(t, "--help")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !strings.Contains(stdout, "sierpinski") {
		t.Errorf("--help output does not mention sierpinski:\n%s", stdout)
	}
}
