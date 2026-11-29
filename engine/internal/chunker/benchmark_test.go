package chunker

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Compare the Go heuristic to source ranges recorded with Roslyn.
func TestBenchmarkMethodBoundaries(t *testing.T) {
	root := filepath.Join("..", "..", "..")
	data, err := os.ReadFile(filepath.Join(root, "evaluation", "method-ranges.json"))
	if err != nil {
		t.Fatal(err)
	}
	var ranges map[string][2]int
	if err = json.Unmarshal(data, &ranges); err != nil {
		t.Fatal(err)
	}
	files := map[string][]CodeChunk{}
	for label, bounds := range ranges {
		path, target, _ := strings.Cut(label, "#")
		t.Run(label, func(t *testing.T) {
			dir := filepath.Join(root, "demo", "CodeBY.Shop")
			if path != "ShopService.cs" {
				dir = os.Getenv("HUMANIZER_SRC")
				if dir == "" {
					t.Skip("set HUMANIZER_SRC to the pinned src/Humanizer directory")
				}
			}
			chunks, ok := files[path]
			if !ok {
				source, err := os.ReadFile(filepath.Join(dir, path))
				if err != nil {
					t.Fatal(err)
				}
				chunks, err = NewLanguageAwareChunker().ChunkFile(path, source)
				if err != nil {
					t.Fatal(err)
				}
				files[path] = chunks
			}
			symbol, _, _ := strings.Cut(target, "@")
			for _, c := range chunks {
				if c.SymbolName == symbol && c.StartLine == bounds[0] && c.EndLine == bounds[1] {
					return
				}
			}
			t.Errorf("expected method %s spanning lines %v", symbol, bounds)
		})
	}
}
