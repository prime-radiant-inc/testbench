package cli

import (
	"fmt"
	"strings"

	"fractals/internal/escapetime"
	"github.com/spf13/cobra"
)

func newJuliaCmd() *cobra.Command {
	var width, height, iterations int
	var creal, cimag float64
	cmd := &cobra.Command{
		Use:   "julia",
		Short: "Render a Julia set",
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
			if err := finiteFloat("creal", creal); err != nil {
				return err
			}
			if err := finiteFloat("cimag", cimag); err != nil {
				return err
			}
			palette, err := escapePalette(cmd)
			if err != nil {
				return err
			}
			rows := escapetime.Julia(width, height, iterations, creal, cimag, palette)
			fmt.Fprintln(cmd.OutOrStdout(), strings.Join(rows, "\n"))
			return nil
		},
	}
	cmd.Flags().IntVar(&width, "width", 80, "output width in characters")
	cmd.Flags().IntVar(&height, "height", 24, "output height in rows")
	cmd.Flags().IntVar(&iterations, "iterations", 100, "maximum escape-time iterations")
	cmd.Flags().Float64Var(&creal, "creal", -0.8, "real part of the Julia constant c")
	cmd.Flags().Float64Var(&cimag, "cimag", 0.156, "imaginary part of the Julia constant c")
	cmd.Flags().String("char", "", "single fill character (default: gradient palette)")
	return cmd
}
