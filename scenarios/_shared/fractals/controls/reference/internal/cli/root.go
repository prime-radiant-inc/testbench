package cli

import (
	"fmt"
	"os"

	"github.com/spf13/cobra"
)

// newRootCmd builds the top-level `fractals` command with every subcommand
// attached. Tests drive this directly via SetArgs/SetOut/SetErr.
func newRootCmd() *cobra.Command {
	root := &cobra.Command{
		Use:           "fractals",
		Short:         "Render ASCII-art fractals to stdout",
		SilenceUsage:  true,
		SilenceErrors: true,
	}
	root.AddCommand(newSierpinskiCmd())
	root.AddCommand(newFernCmd())
	root.AddCommand(newMandelbrotCmd())
	root.AddCommand(newJuliaCmd())
	root.AddCommand(newBurningShipCmd())
	root.AddCommand(newNewtonCmd())
	return root
}

// Execute runs the root command and prints any error as a bare message to
// stderr (no cobra "Error:" prefix, no usage dump). main() maps a non-nil
// return to exit code 1.
func Execute() error {
	cmd := newRootCmd()
	err := cmd.Execute()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
	}
	return err
}
