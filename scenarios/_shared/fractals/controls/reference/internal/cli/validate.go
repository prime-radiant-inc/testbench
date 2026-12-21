package cli

import (
	"fmt"
	"math"
	"unicode"
	"unicode/utf8"
)

// positiveInt requires v >= 1. name is the bare flag name (e.g. "size");
// this function owns the "--" prefix and the full message.
func positiveInt(name string, v int) error {
	if v < 1 {
		return fmt.Errorf("--%s must be a positive integer (got %d)", name, v)
	}
	return nil
}

// nonNegativeInt requires v >= 0 (used by --depth).
func nonNegativeInt(name string, v int) error {
	if v < 0 {
		return fmt.Errorf("--%s must be zero or a positive integer (got %d)", name, v)
	}
	return nil
}

// finiteFloat rejects NaN and ±Inf (used by --creal and --cimag).
func finiteFloat(name string, v float64) error {
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return fmt.Errorf("--%s must be a finite number", name)
	}
	return nil
}

// singleChar requires s to be exactly one printable rune. A single space is
// permitted; "", multi-rune strings, and control/whitespace runes such as
// newline, carriage return, and tab are rejected.
func singleChar(name, s string) (rune, error) {
	if utf8.RuneCountInString(s) != 1 {
		return 0, fmt.Errorf("--%s must be a single printable character", name)
	}
	r, _ := utf8.DecodeRuneInString(s)
	if !unicode.IsPrint(r) {
		return 0, fmt.Errorf("--%s must be a single printable character", name)
	}
	return r, nil
}
