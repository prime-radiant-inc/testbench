package cli

import (
	"fmt"
	"strings"

	"fractals/internal/escapetime"
	"github.com/spf13/cobra"
)

func newBurningShipCmd() *cobra.Command {
	var width, height, iterations int
	cmd := &cobra.Command{
		Use:   "burningship",
		Short: "Render the Burning Ship fractal",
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
			palette, err := escapePalette(cmd)
			if err != nil {
				return err
			}
			rows := escapetime.BurningShip(width, height, iterations, palette)
			fmt.Fprintln(cmd.OutOrStdout(), strings.Join(rows, "\n"))
			return nil
		},
	}
	cmd.Flags().IntVar(&width, "width", 80, "output width in characters")
	cmd.Flags().IntVar(&height, "height", 24, "output height in rows")
	cmd.Flags().IntVar(&iterations, "iterations", 100, "maximum escape-time iterations")
	cmd.Flags().String("char", "", "single fill character (default: gradient palette)")
	return cmd
}
