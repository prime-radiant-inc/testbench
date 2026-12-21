package cli

import (
	"fmt"
	"strings"

	"github.com/spf13/cobra"

	"fractals/internal/fern"
)

func newFernCmd() *cobra.Command {
	var (
		width  int
		height int
		points int
		seed   int64
		char   string
	)
	cmd := &cobra.Command{
		Use:   "fern",
		Short: "Render a Barnsley fern",
		RunE: func(cmd *cobra.Command, args []string) error {
			if err := positiveInt("width", width); err != nil {
				return err
			}
			if err := positiveInt("height", height); err != nil {
				return err
			}
			if err := positiveInt("points", points); err != nil {
				return err
			}
			ch, err := singleChar("char", char)
			if err != nil {
				return err
			}
			rows := fern.Generate(width, height, points, seed, ch)
			fmt.Fprintln(cmd.OutOrStdout(), strings.Join(rows, "\n"))
			return nil
		},
	}
	cmd.Flags().IntVar(&width, "width", 40, "output width in columns")
	cmd.Flags().IntVar(&height, "height", 50, "output height in rows")
	cmd.Flags().IntVar(&points, "points", 50000, "number of chaos-game iterations")
	cmd.Flags().Int64Var(&seed, "seed", 1, "PRNG seed")
	cmd.Flags().StringVar(&char, "char", "*", "fill character")
	return cmd
}
