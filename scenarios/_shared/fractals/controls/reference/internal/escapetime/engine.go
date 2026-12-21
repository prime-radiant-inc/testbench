package escapetime

import (
	"math"
	"strings"

	"fractals/internal/plane"
)

// Step reports the iteration at which a pixel escaped and whether it escaped.
// Contract: escaped == true  => 0 <= count <= maxIter-1
//
//	escaped == false => count is ignored (the pixel is treated as in-set)
type Step func(cx, cy float64) (count int, escaped bool)

// Render runs the shared escape-time loop over a width x height grid and maps
// each cell's escape iteration to a palette rune, returning one string per row.
//
// It assumes validated inputs: width, height, maxIter >= 1 and len(palette) >= 2.
// In-set points (escaped == false) yield n == maxIter and map to palette[len-1];
// escaped points (n < maxIter) yield a fraction < 1 and therefore an index in
// [0, len-2] — they can never land on the in-set glyph. All division is float64.
func Render(width, height, maxIter int, region plane.Region, palette []rune, step Step) []string {
	rows := make([]string, height)
	for i := 0; i < height; i++ {
		var b strings.Builder
		for j := 0; j < width; j++ {
			cx, cy := region.At(i, j, width, height)
			count, escaped := step(cx, cy)
			n := maxIter
			if escaped {
				n = count
			}
			idx := int(math.Floor(float64(n) / float64(maxIter) * float64(len(palette)-1)))
			if idx < 0 {
				idx = 0
			}
			if idx > len(palette)-1 {
				idx = len(palette) - 1
			}
			b.WriteRune(palette[idx])
		}
		rows[i] = b.String()
	}
	return rows
}
