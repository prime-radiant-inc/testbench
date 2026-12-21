package escapetime

import "fractals/internal/plane"

// Julia renders a Julia set: z0 is the pixel and c = creal + i*cimag is fixed.
func Julia(width, height, iterations int, creal, cimag float64, palette []rune) []string {
	region := plane.Region{XMin: -1.5, XMax: 1.5, YMin: -1.5, YMax: 1.5}
	step := func(cx, cy float64) (int, bool) {
		zr, zi := cx, cy
		for n := 0; n < iterations; n++ {
			zr, zi = zr*zr-zi*zi+creal, 2*zr*zi+cimag
			if zr*zr+zi*zi > 4 {
				return n, true
			}
		}
		return iterations, false
	}
	return Render(width, height, iterations, region, palette, step)
}
