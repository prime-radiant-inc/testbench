package cli

import "github.com/spf13/cobra"

// escapePalette builds the palette for the escape-time subcommands. When --char
// was not supplied it returns the 10-rune gradient; when --char was supplied
// (including --char "") it validates the value via singleChar and returns the
// 2-rune palette {' ', X}. Omission is detected with Flags().Changed, so
// --char "" fails validation instead of silently selecting the gradient.
func escapePalette(cmd *cobra.Command) ([]rune, error) {
	if !cmd.Flags().Changed("char") {
		return []rune(" .:-=+*#%@"), nil
	}
	s, err := cmd.Flags().GetString("char")
	if err != nil {
		return nil, err
	}
	ch, err := singleChar("char", s)
	if err != nil {
		return nil, err
	}
	return []rune{' ', ch}, nil
}
