package main

import (
	"os"

	"fractals/internal/cli"
)

func main() {
	if cli.Execute() != nil {
		os.Exit(1)
	}
}
