package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// fakeServer points the uploader at a local HTTP server and gives it a config with no tuning to speak of.
func fakeServer(t *testing.T, h http.HandlerFunc) {
	t.Helper()
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	oldCfg, oldBackoff, oldSync := cfg, retryBackoff, syncDir
	cfg = Config{ServerURL: srv.URL, APIKey: "secret", ChunkBytes: 64 << 10, IntervalSec: 60, HeartbeatSec: 120}
	retryBackoff = 0
	syncDir = t.TempDir()
	statusSeen = map[string]string{}
	t.Cleanup(func() { cfg, retryBackoff, syncDir = oldCfg, oldBackoff, oldSync })
}

// penFile writes a recording where the pen keeps it and returns the row the pen's database would hold.
func penFile(t *testing.T, data []byte) Recording {
	t.Helper()
	dir := t.TempDir()
	root = dir
	t.Cleanup(func() { root = "" })
	rel := "/mnt/sdcard/record/20261206100000_meeting.wav"
	if err := os.MkdirAll(filepath.Join(dir, filepath.Dir(rel)), 0o755); err != nil {
		t.Fatal(err)
	}
	wav := filepath.Join(dir, rel)
	if err := os.WriteFile(wav, data, 0o644); err != nil {
		t.Fatal(err)
	}
	old := time.Now().Add(-10 * time.Minute)
	os.Chtimes(wav, old, old)
	return Recording{ID: 1, Type: "会议", Title: "12月6日10点的会议", DurationSec: 120, WavPath: rel, Marks: []int{3}}
}

func TestUploadSendsWholeFile(t *testing.T) {
	data := bytes.Repeat([]byte("abcdefgh"), 40_000) // 320 KB, five chunks
	var got []byte
	var inits, patches, completes int32
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-API-Key") != "secret" {
			w.WriteHeader(401)
			return
		}
		switch {
		case r.URL.Path == "/api/device/uploads/init" && r.Method == "POST":
			atomic.AddInt32(&inits, 1)
			json.NewEncoder(w).Encode(map[string]any{"upload_id": "u1", "status": "uploading", "offset": 0, "total_size": len(data)})
		case strings.HasPrefix(r.URL.Path, "/api/device/uploads/u1") && r.Method == "PATCH":
			atomic.AddInt32(&patches, 1)
			if r.Header.Get("X-Offset") != fmt.Sprint(len(got)) {
				w.WriteHeader(409)
				json.NewEncoder(w).Encode(map[string]any{"detail": "偏移超出已接收长度", "offset": len(got)})
				return
			}
			b, _ := io.ReadAll(r.Body)
			got = append(got, b...)
			json.NewEncoder(w).Encode(map[string]any{"offset": len(got)})
		case r.URL.Path == "/api/device/uploads/u1/complete":
			atomic.AddInt32(&completes, 1)
			json.NewEncoder(w).Encode(map[string]any{"upload_id": "u1", "status": "completed", "recording_id": 7})
		case r.URL.Path == "/api/device/recordings":
			json.NewEncoder(w).Encode([]map[string]any{{"client_key": "x", "title": "t", "status": "uploaded"}})
		default:
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
			w.WriteHeader(404)
		}
	})
	rec := penFile(t, data)
	if err := uploadRecording(rec, int64(len(data))); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, data) {
		t.Fatalf("server got %d bytes, want %d", len(got), len(data))
	}
	if inits != 1 || completes != 1 {
		t.Fatalf("inits=%d completes=%d, want 1 and 1", inits, completes)
	}
}

// The connection dies mid-upload: the pen asks how much arrived and continues from there instead of starting over.
func TestUploadResumesAfterInterruption(t *testing.T) {
	data := bytes.Repeat([]byte("0123456789"), 30_000) // 300 KB
	var got []byte
	var refused int32
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/api/device/uploads/init":
			json.NewEncoder(w).Encode(map[string]any{"upload_id": "u1", "status": "uploading", "offset": len(got), "total_size": len(data)})
		case r.URL.Path == "/api/device/uploads/u1" && r.Method == "GET":
			json.NewEncoder(w).Encode(map[string]any{"upload_id": "u1", "status": "uploading", "offset": len(got), "total_size": len(data)})
		case r.URL.Path == "/api/device/uploads/u1" && r.Method == "PATCH":
			// The first chunk after 128 KB never gets through, three times over (the request's own retries).
			if len(got) >= 128<<10 && atomic.AddInt32(&refused, 1) <= 3 {
				w.WriteHeader(500)
				return
			}
			if r.Header.Get("X-Offset") != fmt.Sprint(len(got)) {
				w.WriteHeader(409)
				json.NewEncoder(w).Encode(map[string]any{"offset": len(got)})
				return
			}
			b, _ := io.ReadAll(r.Body)
			got = append(got, b...)
			json.NewEncoder(w).Encode(map[string]any{"offset": len(got)})
		case r.URL.Path == "/api/device/uploads/u1/complete":
			json.NewEncoder(w).Encode(map[string]any{"upload_id": "u1", "status": "completed", "recording_id": 7})
		case r.URL.Path == "/api/device/recordings":
			json.NewEncoder(w).Encode([]map[string]any{})
		default:
			w.WriteHeader(404)
		}
	})
	rec := penFile(t, data)
	if err := uploadRecording(rec, int64(len(data))); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, data) {
		t.Fatalf("server got %d bytes, want %d", len(got), len(data))
	}
	if refused < 4 {
		t.Fatalf("refused %d times, want the interruption to have been exercised", refused)
	}
}

// A file the server already has is not sent again.
func TestUploadSkipsCompletedFile(t *testing.T) {
	var sent int32
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "POST" && r.URL.Path == "/api/device/uploads/init" {
			json.NewEncoder(w).Encode(map[string]any{"upload_id": "u1", "status": "completed", "offset": 10, "recording_id": 7})
			return
		}
		atomic.AddInt32(&sent, 1)
		w.WriteHeader(404)
	})
	rec := penFile(t, []byte("0123456789"))
	if err := uploadRecording(rec, 10); err != nil {
		t.Fatal(err)
	}
	if sent != 0 {
		t.Fatalf("sent %d further requests for a completed file, want 0", sent)
	}
}

// A wrong key is not retried (no point hammering the server).
func TestUnauthorizedIsNotRetried(t *testing.T) {
	var calls int32
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		w.WriteHeader(401)
		io.WriteString(w, `{"detail":"设备密钥无效或已停用"}`)
	})
	if err := heartbeat(); err == nil {
		t.Fatal("want an error")
	}
	if calls != 1 {
		t.Fatalf("calls = %d, want 1", calls)
	}
}

// The beat carries battery and charging state, and a clock an hour behind is stepped to the server's time.
func TestHeartbeatReportsStateAndStepsClock(t *testing.T) {
	serverMs := time.Now().Add(time.Hour).UnixMilli()
	var body heartbeatPayload
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/device/heartbeat" {
			w.WriteHeader(404)
			return
		}
		json.NewDecoder(r.Body).Decode(&body)
		json.NewEncoder(w).Encode(map[string]any{
			"server_time_ms": serverMs,
			"config":         map[string]any{"intervalSec": 30, "heartbeatSec": 60, "minDurationSec": 5, "chunkBytes": 2048},
			"recordings":     []map[string]any{{"client_key": "a", "title": "会议", "status": "summarized"}},
		})
	})
	var stepped int64
	oldSet := setClock
	setClock = func(epoch int64) error { stepped = epoch; return nil }
	defer func() { setClock = oldSet }()

	if err := heartbeat(); err != nil {
		t.Fatal(err)
	}
	if body.SN != sn || body.Version != version {
		t.Fatalf("beat says sn=%q version=%q", body.SN, body.Version)
	}
	if body.DeviceTimeMs == 0 {
		t.Fatal("beat carries no device time, the server can't measure the clock")
	}
	if want := serverMs / 1000; stepped != want {
		t.Fatalf("clock set to %d, want %d", stepped, want)
	}
	if got := readTrim(filepath.Join(syncDir, "clock_status")); got != "synced" {
		t.Fatalf("clock_status = %q, want synced", got)
	}
	if cfg.IntervalSec != 30 || cfg.HeartbeatSec != 60 || cfg.MinDurationSec != 5 || cfg.ChunkBytes != 2048 {
		t.Fatalf("server config not applied: %+v", cfg)
	}
	if statusSeen["a"] != "summarized" {
		t.Fatalf("status not noted: %v", statusSeen)
	}
}

// A clock that is only a few seconds off is left alone.
func TestClockWithinLimitIsLeftAlone(t *testing.T) {
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {})
	oldSet := setClock
	setClock = func(int64) error { t.Fatal("clock was stepped for a 3 s difference"); return nil }
	defer func() { setClock = oldSet }()
	syncClock(time.Now().Add(3 * time.Second).UnixMilli())
}

// The connection goes dead mid-upload (server stops reading): the upload gives up after the stall limit instead
// of hanging for half an hour.
func TestStalledUploadGivesUp(t *testing.T) {
	stallLimit = 2 * time.Second
	defer func() { stallLimit = 90 * time.Second }()
	release := make(chan struct{})
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {
		io.CopyN(io.Discard, r.Body, 1<<20) // take 1 MB, then stop reading
		<-release
	})
	defer close(release)
	start := time.Now()
	err := callOnce("PATCH", "/api/device/uploads/u1", strings.NewReader(strings.Repeat("x", 64<<20)), 64<<20, "audio/wav", nil, nil)
	if err == nil || !strings.Contains(err.Error(), "no progress") {
		t.Fatalf("err = %v, want a stall error", err)
	}
	if d := time.Since(start); d > 15*time.Second {
		t.Fatalf("took %v to give up", d)
	}
}

// The pen reports the recordings it still holds, then frees the one the server asks it to delete.
func TestReportFilesAndApplyDeletes(t *testing.T) {
	rec := penFile(t, []byte("0123456789"))
	var reported struct {
		SN    string       `json:"sn"`
		Files []fileReport `json:"files"`
	}
	var ack struct {
		Deleted []string            `json:"deleted"`
		Failed  []map[string]string `json:"failed"`
	}
	fakeServer(t, func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/device/files":
			json.NewDecoder(r.Body).Decode(&reported)
			json.NewEncoder(w).Encode(map[string]any{"synced": 1, "removed": 0})
		case "/api/device/files/deleted":
			json.NewDecoder(r.Body).Decode(&ack)
			json.NewEncoder(w).Encode(map[string]any{"deleted": 1, "failed": 0})
		default:
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
			w.WriteHeader(404)
		}
	})
	recs := []Recording{rec}

	if err := reportFiles(recs); err != nil {
		t.Fatal(err)
	}
	if len(reported.Files) != 1 {
		t.Fatalf("reported %+v, want the one file on the pen", reported.Files)
	}
	if f := reported.Files[0]; f.ClientKey != rec.WavPath || f.Size != 10 || f.Uploaded {
		t.Fatalf("reported %+v, want the pen's file, 10 bytes, not uploaded", f)
	}

	applyDeletes(recs, []string{rec.WavPath})
	if _, err := os.Stat(filepath.Join(root, rec.WavPath)); !os.IsNotExist(err) {
		t.Fatalf("file still on the pen: %v", err)
	}
	if len(ack.Deleted) != 1 || ack.Deleted[0] != rec.WavPath || len(ack.Failed) != 0 {
		t.Fatalf("ack = %+v, want the file reported as deleted", ack)
	}

	if err := reportFiles(recs); err != nil {
		t.Fatal(err)
	}
	if len(reported.Files) != 0 {
		t.Fatalf("reported %+v after the delete, want nothing", reported.Files)
	}
}

func TestRecordingBusy(t *testing.T) {
	dir := t.TempDir()
	done := filepath.Join(dir, "20260101090000_meeting.wav")
	os.WriteFile(done, []byte("x"), 0o644)
	old := time.Now().Add(-10 * time.Minute)
	os.Chtimes(done, old, old)
	recs := []Recording{{WavPath: done}}
	if recordingBusy(recs) {
		t.Fatal("busy with only an old recording")
	}
	live := filepath.Join(dir, "20260101100000_meeting.wav") // not in the database yet: being recorded
	os.WriteFile(live, []byte("x"), 0o644)
	if !recordingBusy(recs) {
		t.Fatal("not busy while a new .wav is being written")
	}
}
