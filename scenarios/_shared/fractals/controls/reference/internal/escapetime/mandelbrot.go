package escapetime

import "fractals/internal/plane"

// Mandelbrot renders the Mandelbrot set: c is the pixel, z0 = 0, z <- z*z + c.
func Mandelbrot(width, height, iterations int, palette []rune) []string {
	region := plane.Region{XMin: -2.5, XMax: 1.0, YMin: -1.0, YMax: 1.0}
	step := func(cx, cy float64) (int, bool) {
		zr, zi := 0.0, 0.0
		for n := 0; n < iterations; n++ {
			zr, zi = zr*zr-zi*zi+cx, 2*zr*zi+cy
			if zr*zr+zi*zi > 4 {
				return n, true
			}
		}
		return iterations, false
	}
	return Render(width, height, iterations, region, palette, step)
}
