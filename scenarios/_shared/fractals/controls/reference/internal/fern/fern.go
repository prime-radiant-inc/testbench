package fern

import (
	"math"
	"math/rand"
)

const (
	xmin = -2.65
	xmax = 2.65
	ymin = 0.0
	ymax = 10.0
)

// Generate renders a Barnsley fern via the chaos game into a width×height grid
// of runes, returning one string per row. Marked cells use char; empty cells
// are spaces. The chaos game is driven by a seeded math/rand source, so output
// is byte-identical for a fixed seed.
func Generate(width, height, points int, seed int64, char rune) []string {
	grid := make([][]bool, height)
	for i := range grid {
		grid[i] = make([]bool, width)
	}

	rng := rand.New(rand.NewSource(seed))
	x, y := 0.0, 0.0
	for p := 0; p < points; p++ {
		r := rng.Float64()
		switch {
		case r < 0.01:
			x, y = 0.0, 0.16*y
		case r < 0.86:
			x, y = 0.85*x+0.04*y, -0.04*x+0.85*y+1.6
		case r < 0.93:
			x, y = 0.20*x-0.26*y, 0.23*x+0.22*y+1.6
		default:
			x, y = -0.15*x+0.28*y, 0.26*x+0.24*y+0.44
		}
		col := int(math.Round((x - xmin) / (xmax - xmin) * float64(width-1)))
		row := int(math.Round((ymax - y) / (ymax - ymin) * float64(height-1)))
		if col >= 0 && col < width && row >= 0 && row < height {
			grid[row][col] = true
		}
	}

	rows := make([]string, height)
	for i := 0; i < height; i++ {
		runes := make([]rune, width)
		for j := 0; j < width; j++ {
			if grid[i][j] {
				runes[j] = char
			} else {
				runes[j] = ' '
			}
		}
		rows[i] = string(runes)
	}
	return rows
}
