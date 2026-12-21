// Package sierpinski renders a Sierpinski triangle as centered ASCII art via
// recursive subdivision.
package sierpinski

import "strings"

// Generate builds a Sierpinski triangle of the given number of rows (size) and
// maximum recursion depth, using char as the fill glyph. It returns one string
// per row, apex first. Row r is centered with size-1-r leading spaces and holds
// r+1 cells joined by single spaces; the base row is 2*size-1 characters wide.
// Inputs are assumed validated (size >= 1, depth >= 0).
func Generate(size, depth int, char rune) []string {
	filled := make([][]bool, size)
	for r := range filled {
		filled[r] = make([]bool, r+1)
	}

	var recurse func(r0, n, off, d int)
	recurse = func(r0, n, off, d int) {
		if d == 0 || n <= 1 {
			for i := 0; i < n; i++ {
				row := r0 + i
				for c := off; c <= off+i; c++ {
					filled[row][c] = true
				}
			}
			return
		}
		h := n / 2
		recurse(r0, h, off, d-1)
		// Bottom subtriangles span the remaining rows (n-h), so non-power-of-
		// two sizes still cover the full base row; for power-of-two n, n-h == h
		// and this is identical to the symmetric subdivision.
		recurse(r0+h, n-h, off, d-1)
		recurse(r0+h, n-h, off+h, d-1)
	}
	recurse(0, size, 0, depth)

	rows := make([]string, size)
	for r := 0; r < size; r++ {
		var b strings.Builder
		for s := 0; s < size-1-r; s++ {
			b.WriteRune(' ')
		}
		for c := 0; c <= r; c++ {
			if c > 0 {
				b.WriteRune(' ')
			}
			if filled[r][c] {
				b.WriteRune(char)
			} else {
				b.WriteRune(' ')
			}
		}
		rows[r] = b.String()
	}
	return rows
}
