package main

import (
	"encoding/csv"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var invalidReelIDChars = regexp.MustCompile(`[^a-zA-Z0-9._-]+`)

type Config struct {
	CSVPath        string
	BufferDir      string
	IncomingDir    string
	StagingDir     string
	StartupDelay   time.Duration
	DownloadFormat string
}

type ReelJob struct {
	ID              string
	URL             string
	SourceTimestamp string
}

type ReelMetadata struct {
	ID        string `json:"id"`
	URL       string `json:"url"`
	Timestamp string `json:"timestamp"`
}

func getenv(key string, fallback string) string {
	if value, ok := os.LookupEnv(key); ok && strings.TrimSpace(value) != "" {
		return value
	}
	return fallback
}

func loadConfig() Config {
	bufferDir := getenv("BUFFER_DIR", "/app/buffer")
	return Config{
		CSVPath:        getenv("CSV_PATH", "/app/urls.csv"),
		BufferDir:      bufferDir,
		IncomingDir:    filepath.Join(bufferDir, "incoming"),
		StagingDir:     filepath.Join(bufferDir, ".staging"),
		StartupDelay:   time.Duration(parseIntEnv("STARTUP_DELAY_SECONDS", 0)) * time.Second,
		DownloadFormat: getenv("YT_DLP_FORMAT", "worstvideo[ext=mp4]+worstaudio[ext=m4a]/worst[ext=mp4]/worst"),
	}
}

func parseIntEnv(key string, fallback int) int {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback
	}

	value, err := strconv.Atoi(raw)
	if err != nil {
		log.Printf("invalid %s=%q, using default=%d", key, raw, fallback)
		return fallback
	}

	return value
}

func ensureDirectories(cfg Config) error {
	for _, path := range []string{cfg.BufferDir, cfg.IncomingDir, cfg.StagingDir} {
		if err := os.MkdirAll(path, 0o755); err != nil {
			return fmt.Errorf("create directory %s: %w", path, err)
		}
	}
	return nil
}

func sanitizeReelID(raw string) string {
	cleaned := invalidReelIDChars.ReplaceAllString(strings.TrimSpace(raw), "-")
	return strings.Trim(cleaned, "-._")
}

func isHeaderRow(record []string) bool {
	if len(record) < 3 {
		return false
	}

	first := strings.ToLower(strings.TrimSpace(record[0]))
	second := strings.ToLower(strings.TrimSpace(record[1]))
	third := strings.ToLower(strings.TrimSpace(record[2]))

	return (first == "id" || first == "reel_id") && second == "url" && third == "timestamp"
}

func parseTimestamp(raw string) (string, error) {
	value := strings.TrimSpace(raw)
	if value == "" {
		return "", errors.New("timestamp is required")
	}

	if unixSeconds, err := strconv.ParseInt(value, 10, 64); err == nil {
		return time.Unix(unixSeconds, 0).UTC().Format(time.RFC3339), nil
	}

	layouts := []string{
		time.RFC3339Nano,
		time.RFC3339,
		"2006-01-02 15:04:05",
		"2006-01-02T15:04:05",
		"2006-01-02",
	}

	for _, layout := range layouts {
		parsed, err := time.Parse(layout, value)
		if err == nil {
			return parsed.Format(time.RFC3339), nil
		}
	}

	return "", fmt.Errorf("invalid timestamp %q", value)
}

func readJobs(csvPath string) ([]ReelJob, error) {
	file, err := os.Open(csvPath)
	if err != nil {
		return nil, fmt.Errorf("open csv: %w", err)
	}
	defer file.Close()

	reader := csv.NewReader(file)
	reader.FieldsPerRecord = -1

	jobs := []ReelJob{}
	rowNumber := 0

	for {
		record, err := reader.Read()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, fmt.Errorf("read csv row %d: %w", rowNumber+1, err)
		}

		rowNumber++
		if len(record) == 0 {
			continue
		}
		if rowNumber == 1 && isHeaderRow(record) {
			continue
		}
		if len(record) < 3 {
			return nil, fmt.Errorf("row %d must contain id, url, and timestamp", rowNumber)
		}

		reelID := sanitizeReelID(record[0])
		if reelID == "" {
			return nil, fmt.Errorf("row %d has an invalid id", rowNumber)
		}

		rawURL := strings.TrimSpace(record[1])
		if _, err := url.ParseRequestURI(rawURL); err != nil {
			return nil, fmt.Errorf("row %d has invalid url %q: %w", rowNumber, rawURL, err)
		}
		timestamp, err := parseTimestamp(record[2])
		if err != nil {
			return nil, fmt.Errorf("row %d has invalid timestamp %q: %w", rowNumber, record[2], err)
		}

		jobs = append(jobs, ReelJob{
			ID:              reelID,
			URL:             rawURL,
			SourceTimestamp: timestamp,
		})
	}

	return jobs, nil
}

func metadataPathForVideo(videoPath string) string {
	return videoPath + ".json"
}

func writeMetadata(path string, job ReelJob) error {
	metadataFile, err := os.Create(path)
	if err != nil {
		return fmt.Errorf("create metadata file: %w", err)
	}
	defer metadataFile.Close()

	encoder := json.NewEncoder(metadataFile)
	encoder.SetIndent("", "  ")

	if err := encoder.Encode(ReelMetadata{
		ID:        job.ID,
		URL:       job.URL,
		Timestamp: job.SourceTimestamp,
	}); err != nil {
		return fmt.Errorf("encode metadata: %w", err)
	}

	return nil
}

func downloadReel(cfg Config, job ReelJob) error {
	stagingPath := filepath.Join(cfg.StagingDir, job.ID+".mp4")
	stagingMetadataPath := metadataPathForVideo(stagingPath)
	incomingPath := filepath.Join(cfg.IncomingDir, job.ID+".mp4")
	incomingMetadataPath := metadataPathForVideo(incomingPath)

	if err := os.Remove(stagingPath); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("cleanup staging file: %w", err)
	}
	if err := os.Remove(stagingMetadataPath); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("cleanup staging metadata file: %w", err)
	}

	args := []string{
		"--no-progress",
		"--newline",
		"--no-playlist",
		"--merge-output-format",
		"mp4",
		"-f",
		cfg.DownloadFormat,
		"-o",
		stagingPath,
		job.URL,
	}

	log.Printf("fetching id=%s url=%s", job.ID, job.URL)
	cmd := exec.Command("yt-dlp", args...)
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr

	if err := cmd.Run(); err != nil {
		return fmt.Errorf("yt-dlp failed: %w", err)
	}

	if _, err := os.Stat(stagingPath); err != nil {
		return fmt.Errorf("download output missing at %s: %w", stagingPath, err)
	}
	if err := writeMetadata(stagingMetadataPath, job); err != nil {
		return fmt.Errorf("write metadata: %w", err)
	}

	if _, err := os.Stat(incomingPath); err == nil {
		return fmt.Errorf("incoming file already exists: %s", incomingPath)
	} else if !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("check incoming path: %w", err)
	}
	if _, err := os.Stat(incomingMetadataPath); err == nil {
		return fmt.Errorf("incoming metadata file already exists: %s", incomingMetadataPath)
	} else if !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("check incoming metadata path: %w", err)
	}

	if err := os.Rename(stagingMetadataPath, incomingMetadataPath); err != nil {
		return fmt.Errorf("move metadata to incoming: %w", err)
	}

	if err := os.Rename(stagingPath, incomingPath); err != nil {
		_ = os.Remove(incomingMetadataPath)
		return fmt.Errorf("move to incoming: %w", err)
	}

	log.Printf(
		"queued id=%s path=%s timestamp=%s",
		job.ID,
		incomingPath,
		job.SourceTimestamp,
	)
	return nil
}

func main() {
	log.SetFlags(log.LstdFlags | log.LUTC)

	cfg := loadConfig()
	if cfg.StartupDelay > 0 {
		log.Printf("waiting %s before starting downloads", cfg.StartupDelay)
		time.Sleep(cfg.StartupDelay)
	}

	if err := ensureDirectories(cfg); err != nil {
		log.Fatalf("prepare directories: %v", err)
	}

	jobs, err := readJobs(cfg.CSVPath)
	if err != nil {
		log.Fatalf("load jobs: %v", err)
	}

	if len(jobs) == 0 {
		log.Printf("no reel jobs found in %s", cfg.CSVPath)
		return
	}

	successCount := 0
	failureCount := 0

	for _, job := range jobs {
		if err := downloadReel(cfg, job); err != nil {
			failureCount++
			log.Printf("download failed id=%s error=%v", job.ID, err)
			continue
		}
		successCount++
	}

	log.Printf("downloads finished success=%d failure=%d", successCount, failureCount)
	if failureCount > 0 {
		os.Exit(1)
	}
}
