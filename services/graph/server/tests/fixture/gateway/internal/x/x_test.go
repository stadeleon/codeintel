//go:build integration

package x

import (
	"os"
	"path/filepath"
	"testing"
)

func TestContract(t *testing.T) {
	if _, err := os.ReadFile(filepath.Join("..", "..", "..", "contracts", "c.json")); err != nil {
		t.Fatal(err)
	}
}
