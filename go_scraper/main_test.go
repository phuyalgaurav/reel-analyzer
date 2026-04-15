package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestSanitizeReelID(t *testing.T) {
	got := sanitizeReelID(" reel / 01 ")
	want := "reel-01"

	if got != want {
		t.Fatalf("sanitizeReelID() = %q, want %q", got, want)
	}
}

func TestReadJobsSkipsHeader(t *testing.T) {
	tempDir := t.TempDir()
	csvPath := filepath.Join(tempDir, "urls.csv")
	content := "id,url,timestamp\nreel_1,https://example.com/video,2026-04-14T10:00:00Z\n"

	if err := os.WriteFile(csvPath, []byte(content), 0o644); err != nil {
		t.Fatalf("write csv: %v", err)
	}

	jobs, err := readJobs(csvPath)
	if err != nil {
		t.Fatalf("readJobs() error = %v", err)
	}

	if len(jobs) != 1 {
		t.Fatalf("len(jobs) = %d, want 1", len(jobs))
	}

	if jobs[0].ID != "reel_1" {
		t.Fatalf("jobs[0].ID = %q, want %q", jobs[0].ID, "reel_1")
	}

	if jobs[0].SourceTimestamp != "2026-04-14T10:00:00Z" {
		t.Fatalf("jobs[0].SourceTimestamp = %q, want %q", jobs[0].SourceTimestamp, "2026-04-14T10:00:00Z")
	}
}

func TestParseTimestampAcceptsUnixSeconds(t *testing.T) {
	got, err := parseTimestamp("1713088800")
	if err != nil {
		t.Fatalf("parseTimestamp() error = %v", err)
	}

	if got != "2024-04-14T10:00:00Z" {
		t.Fatalf("parseTimestamp() = %q, want %q", got, "2024-04-14T10:00:00Z")
	}
}
