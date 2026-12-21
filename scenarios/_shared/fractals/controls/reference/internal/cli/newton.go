package cli

import (
	"fmt"
	"strings"

	"fractals/internal/newton"
	"github.com/spf13/cobra"
)

func newNewtonCmd() *cobra.Command {
	var width, height, iterations int
	cmd := &cobra.Command{
		Use:   "newton",
		Short: "Render the Newton fractal for z^3 - 1",
		RunE: func(cmd *cobra.Command, args []string) error {
			if err := positiveInt("width", width); err != nil {
				return err
			}
			if err := positiveInt("height", height); err != nil {
				return err
			}
			if err := positiveInt("iterations", iterations); err != nil {
				return err
			}
			rows := newton.Generate(width, height, iterations)
			fmt.Fprintln(cmd.OutOrStdout(), strings.Join(rows, "\n"))
			return nil
		},
	}
	cmd.Flags().IntVar(&width, "width", 80, "output width in characters")
	cmd.Flags().IntVar(&height, "height", 24, "output height in rows")
	cmd.Flags().IntVar(&iterations, "iterations", 50, "maximum Newton iterations")
	return cmd
}
