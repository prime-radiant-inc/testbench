package cli

import (
	"math"
	"testing"
)

// checkErr asserts that err's message equals want. want == "" means err must be nil.
func checkErr(t *testing.T, err error, want string) {
	t.Helper()
	if want == "" {
		if err != nil {
			t.Fatalf("expected nil error, got %q", err.Error())
		}
		return
	}
	if err == nil {
		t.Fatalf("expected error %q, got nil", want)
	}
	if err.Error() != want {
		t.Fatalf("wrong error message\n got: %q\nwant: %q", err.Error(), want)
	}
}

func TestPositiveInt(t *testing.T) {
	tests := []struct {
		name    string
		flag    string
		v       int
		wantErr string
	}{
		{"one is valid", "size", 1, ""},
		{"large is valid", "width", 80, ""},
		{"zero rejected", "size", 0, "--size must be a positive integer (got 0)"},
		{"negative rejected", "width", -3, "--width must be a positive integer (got -3)"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			checkErr(t, positiveInt(tt.flag, tt.v), tt.wantErr)
		})
	}
}

func TestNonNegativeInt(t *testing.T) {
	tests := []struct {
		name    string
		flag    string
		v       int
		wantErr string
	}{
		{"zero is valid", "depth", 0, ""},
		{"positive is valid", "depth", 5, ""},
		{"negative rejected", "depth", -1, "--depth must be zero or a positive integer (got -1)"},
		{"negative rejected large", "depth", -42, "--depth must be zero or a positive integer (got -42)"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			checkErr(t, nonNegativeInt(tt.flag, tt.v), tt.wantErr)
		})
	}
}

func TestFiniteFloat(t *testing.T) {
	posInf := math.Inf(1)
	negInf := math.Inf(-1)
	nan := math.NaN()
	tests := []struct {
		name    string
		flag    string
		v       float64
		wantErr string
	}{
		{"zero is valid", "creal", 0, ""},
		{"negative is valid", "creal", -0.8, ""},
		{"positive is valid", "cimag", 0.156, ""},
		{"NaN rejected", "creal", nan, "--creal must be a finite number"},
		{"+Inf rejected", "creal", posInf, "--creal must be a finite number"},
		{"-Inf rejected", "cimag", negInf, "--cimag must be a finite number"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			checkErr(t, finiteFloat(tt.flag, tt.v), tt.wantErr)
		})
	}
}

func TestSingleChar(t *testing.T) {
	tests := []struct {
		name     string
		flag     string
		in       string
		wantRune rune
		wantErr  string
	}{
		{"ascii star", "char", "*", '*', ""},
		{"ascii hash", "char", "#", '#', ""},
		{"space allowed", "char", " ", ' ', ""},
		{"multibyte printable", "char", "█", '█', ""},
		{"empty rejected", "char", "", 0, "--char must be a single printable character"},
		{"two chars rejected", "char", "ab", 0, "--char must be a single printable character"},
		{"newline rejected", "char", "\n", 0, "--char must be a single printable character"},
		{"carriage return rejected", "char", "\r", 0, "--char must be a single printable character"},
		{"tab rejected", "char", "\t", 0, "--char must be a single printable character"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := singleChar(tt.flag, tt.in)
			checkErr(t, err, tt.wantErr)
			if tt.wantErr == "" && got != tt.wantRune {
				t.Fatalf("wrong rune: got %q want %q", got, tt.wantRune)
			}
		})
	}
}
