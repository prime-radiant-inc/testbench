package cli

import (
	"fmt"
	"strings"

	"github.com/spf13/cobra"

	"fractals/internal/sierpinski"
)

func newSierpinskiCmd() *cobra.Command {
	var (
		size  int
		depth int
		char  string
	)
	cmd := &cobra.Command{
		Use:   "sierpinski",
		Short: "Render a Sierpinski triangle",
		RunE: func(cmd *cobra.Command, args []string) error {
			if err := positiveInt("size", size); err != nil {
				return err
			}
			if err := nonNegativeInt("depth", depth); err != nil {
				return err
			}
			ch, err := singleChar("char", char)
			if err != nil {
				return err
			}
			rows := sierpinski.Generate(size, depth, ch)
			fmt.Fprintln(cmd.OutOrStdout(), strings.Join(rows, "\n"))
			return nil
		},
	}
	cmd.Flags().IntVar(&size, "size", 32, "number of rows")
	cmd.Flags().IntVar(&depth, "depth", 5, "maximum recursion depth")
	cmd.Flags().StringVar(&char, "char", "*", "fill character")
	return cmd
}
