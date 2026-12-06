// e1wifi runs on the Sogou E1 recorder (Buildroot, aarch64) and turns it into a WiFi uploader for a
// meeting-transcriber server on the same network: whenever the pen is on WiFi, it tells the server its clock,
// battery and storage, uploads new recordings in resumable chunks, reads back each recording's state
// (uploaded / transcribed / summarized), reports every recording still on the pen, and deletes the ones the
// server asks it to free. The pen's own database is only read, through the pen's /usr/bin/sqlite3;
// nothing outside /userdata/e1wifi and /userdata/e1sync/state is written, except the audio files the server
// asks to delete.
//
// Files (all under /userdata/e1wifi):
//
//	e1wifi            this program
//	config.json       serverUrl and apiKey (written over USB), plus optional tuning
//	state/uploaded    one line per recording already uploaded
//	log               plain-text log, trimmed at 256 KB
//
// Server API (all with header X-API-Key):
//
//	GET   /api/device/time                     server clock
//	POST  /api/device/heartbeat                battery, charging, storage, network; replies with server time
//	                                           and the list of files to delete
//	POST  /api/device/uploads/init             start or resume an upload: {upload_id, offset, status}
//	PATCH /api/device/uploads/{id}             append one chunk, X-Offset says where it belongs
//	GET   /api/device/uploads/{id}             how much has arrived so far
//	POST  /api/device/uploads/{id}/complete    hand the finished file over for transcription
//	GET   /api/device/recordings?sn=           state of every recording this pen uploaded
//	POST  /api/device/files                    every recording still on the pen, and whether it was uploaded
//	POST  /api/device/files/deleted            what became of the files the server asked to delete
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"path"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

const version = "2.1.0"

type Config struct {
	ServerURL      string `json:"serverUrl"`
	APIKey         string `json:"apiKey"`
	MinDurationSec int    `json:"minDurationSec"`
	IntervalSec    int    `json:"intervalSec"`
	HeartbeatSec   int    `json:"heartbeatSec"`
	ChunkBytes     int64  `json:"chunkBytes"`
}

type Recording struct {
	ID          int      `json:"recordId"`
	Type        string   `json:"type"`
	Title       string   `json:"title"`
	Created     string   `json:"created"`
	DurationSec int      `json:"durationSec"`
	Marks       []int    `json:"marks"`
	WavPath     string   `json:"wavPath"`
	Mp3Path     string   `json:"mp3Path,omitempty"`
	BSSIDs      []string `json:"bssids,omitempty"` // WiFi heard while recording, strongest first (for the place)
}

var (
	home    = env("E1WIFI_HOME", "/userdata/e1wifi")
	dbPath  = env("E1WIFI_DB", "/userdata/databases/E1-DATA.db")
	root    = env("E1WIFI_ROOT", "") // test hook: prefix for /mnt/sdcard paths
	syncDir = env("E1WIFI_SYNC_STATE", "/userdata/e1sync/state")
	once    = os.Getenv("E1WIFI_ONCE") != ""
	cfg     Config
	sn      string
	logFile *os.File
	logMu   sync.Mutex
)

func env(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}

func main() {
	os.MkdirAll(path.Join(home, "state"), 0o755)
	logFile, _ = os.OpenFile(path.Join(home, "log"), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if !singleInstance() {
		return
	}
	data, err := os.ReadFile(path.Join(home, "config.json"))
	if err != nil || json.Unmarshal(data, &cfg) != nil || cfg.ServerURL == "" || cfg.APIKey == "" {
		logf("no usable config.json (need serverUrl and apiKey), exiting")
		return
	}
	cfg.ServerURL = strings.TrimRight(cfg.ServerURL, "/")
	if cfg.IntervalSec <= 0 {
		cfg.IntervalSec = 60
	}
	if cfg.HeartbeatSec <= 0 {
		cfg.HeartbeatSec = 120
	}
	if cfg.ChunkBytes <= 0 {
		cfg.ChunkBytes = 1 << 20
	}
	sn = serial()
	logf("e1wifi %s started, sn=%s server=%s", version, sn, cfg.ServerURL)

	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGTERM, syscall.SIGINT)

	// Cheap checks every 5 s and uploads every IntervalSec in this loop. The heartbeat (every HeartbeatSec, and
	// right away when WiFi comes up, the screen turns on, or something was uploaded) runs on its own goroutine,
	// so a long upload never silences it.
	beatNow := make(chan struct{}, 1)
	poke := func() {
		select {
		case beatNow <- struct{}{}:
		default:
		}
	}
	if !once {
		go func() {
			every := time.Duration(cfg.HeartbeatSec) * time.Second
			var lastBeat time.Time
			for {
				select {
				case <-beatNow:
				case <-time.After(5 * time.Second):
					if time.Since(lastBeat) < every {
						continue
					}
				}
				if !online() {
					continue
				}
				if err := heartbeat(); err != nil {
					logf("heartbeat: %v", err)
					lastBeat = time.Now().Add(30*time.Second - every) // try again in 30 s, not every 5 s
				} else {
					lastBeat = time.Now()
				}
			}
		}()
	}

	var lastScan time.Time
	lastState, lastScreen := "", screenOn()
	lastTick := time.Now()
	for {
		state := "ready"
		if !online() {
			state = "offline"
		}
		screen := screenOn()
		urgent := false
		// The pen suspends to RAM a few minutes after the screen goes dark, freezing this process. The wall clock
		// keeps running through a suspend while Go's monotonic clock doesn't, so a gap between the two means we
		// just woke up: beat and scan right away, and drop connections that died while asleep. (A clock being
		// set also opens a gap; one extra beat is harmless.)
		t := time.Now()
		if gap := t.Round(0).Sub(lastTick.Round(0)) - t.Sub(lastTick); gap > 20*time.Second || gap < -20*time.Second {
			logf("woke up (asleep about %v)", gap.Round(time.Second))
			client.CloseIdleConnections()
			urgent = true
		}
		lastTick = t
		if state != lastState {
			logf("state: %s", state)
			urgent = state == "ready"
			lastState = state
		}
		if screen != lastScreen {
			if screen == "on" {
				urgent = true
			}
			lastScreen = screen
		}
		if urgent {
			poke() // the beat goes out first, before any upload
		}
		if state == "ready" {
			if urgent || time.Since(lastScan) >= time.Duration(cfg.IntervalSec)*time.Second {
				if recs, err := recordingsFresh(0); err != nil {
					logf("%v", err)
				} else {
					if uploadNew(recs) > 0 {
						poke()
					}
					if err := reportFiles(recs); err != nil {
						logf("report files: %v", err)
					}
				}
				lastScan = time.Now()
			}
			if once {
				if err := heartbeat(); err != nil {
					logf("heartbeat: %v", err)
				}
			}
		}
		if once {
			return
		}
		select {
		case <-stop:
			logf("stopped")
			return
		case <-time.After(5 * time.Second):
		}
	}
}

// screenOn reports "on", "off" or "" (unknown) from the backlight.
func screenOn() string {
	if dirs, _ := os.ReadDir("/sys/class/backlight"); len(dirs) > 0 {
		base := "/sys/class/backlight/" + dirs[0].Name()
		if p := readTrim(base + "/bl_power"); p != "" && p != "0" {
			return "off"
		}
		if b := readTrim(base + "/brightness"); b != "" {
			if b == "0" {
				return "off"
			}
			return "on"
		}
	}
	if b := readTrim("/sys/class/graphics/fb0/blank"); b != "" {
		if b == "0" {
			return "on"
		}
		return "off"
	}
	return ""
}

// ---------- pen state ----------

func serial() string {
	if s := os.Getenv("E1WIFI_SN"); s != "" {
		return s
	}
	b, _ := os.ReadFile("/proc/cmdline")
	for _, f := range strings.Fields(string(b)) {
		if strings.HasPrefix(f, "androidboot.serialno=") {
			return strings.TrimPrefix(f, "androidboot.serialno=")
		}
	}
	return "unknown"
}

// wpaCli finds wpa_cli even when started from the boot hook with a minimal PATH.
func wpaCli() string {
	for _, p := range []string{"/usr/sbin/wpa_cli", "/sbin/wpa_cli", "/usr/bin/wpa_cli", "/bin/wpa_cli"} {
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return "wpa_cli"
}

func online() bool {
	if os.Getenv("E1WIFI_FORCE_ONLINE") != "" {
		return true
	}
	out, err := exec.Command(wpaCli(), "status").Output()
	if err != nil {
		// can't ask wpa_supplicant: assume online and let the upload itself tell us
		return true
	}
	return strings.Contains(string(out), "wpa_state=COMPLETED")
}

func ssid() string { return wpaField("ssid") }

func wpaField(name string) string {
	out, _ := exec.Command(wpaCli(), "status").Output()
	for _, l := range strings.Split(string(out), "\n") {
		if strings.HasPrefix(l, name+"=") {
			return strings.TrimPrefix(l, name+"=")
		}
	}
	return ""
}

func readTrim(p string) string {
	b, _ := os.ReadFile(p)
	return strings.TrimSpace(string(b))
}

func battery() (int, bool) {
	n, _ := strconv.Atoi(readTrim("/sys/class/power_supply/battery/capacity"))
	st := readTrim("/sys/class/power_supply/battery/status")
	return n, st == "Charging" || st == "Full"
}

func freeBytes() int64 {
	var s syscall.Statfs_t
	if syscall.Statfs(local("/mnt/sdcard"), &s) != nil {
		return -1
	}
	return int64(s.Bavail) * int64(s.Bsize)
}

func local(p string) string {
	if strings.HasPrefix(p, "/sdcard/") {
		p = "/mnt" + p
	}
	return root + p
}

func firmware() string {
	b, _ := os.ReadFile("/etc/sogou/system_version.info")
	var v map[string]any
	if json.Unmarshal(b, &v) == nil {
		if s, ok := v["system_version"].(string); ok {
			return s
		}
	}
	return ""
}

var (
	recsMu   sync.Mutex
	recsAt   time.Time
	recsLast []Recording
)

// recordingsFresh reuses a read from the last maxAge instead of querying the database the pen's own app is
// writing to again (the heartbeat rides on the upload scan's read).
func recordingsFresh(maxAge time.Duration) ([]Recording, error) {
	recsMu.Lock()
	if recsLast != nil && time.Since(recsAt) < maxAge {
		r := recsLast
		recsMu.Unlock()
		return r, nil
	}
	recsMu.Unlock()
	r, err := recordings()
	if err == nil {
		recsMu.Lock()
		recsLast, recsAt = r, time.Now()
		recsMu.Unlock()
	}
	return r, err
}

// recordings reads the pen's database through its own sqlite3 (read-only query).
func recordings() ([]Recording, error) {
	sep := "\x1f"
	q := "SELECT id, recordTypeName, titleName, createTime, replace(replace(ifnull(aiTagData,''), char(10), ''), char(13), ''), " +
		"waveFormDuration, waveFormPath, ifnull(playbackPath,''), replace(replace(ifnull(locationWifiList,''), char(10), ''), char(13), '') FROM record_table WHERE recordType != 8 AND waveFormPath LIKE '%.wav' ORDER BY id"
	out, err := exec.Command(env("E1WIFI_SQLITE", "/usr/bin/sqlite3"), "-readonly", "-cmd", ".timeout 5000", "-separator", sep, dbPath, q).Output()
	if err != nil {
		return nil, fmt.Errorf("sqlite3: %v", err)
	}
	var recs []Recording
	sc := bufio.NewScanner(strings.NewReader(string(out)))
	sc.Buffer(make([]byte, 1<<20), 1<<20)
	for sc.Scan() {
		f := strings.Split(sc.Text(), sep)
		if len(f) < 9 {
			continue
		}
		id, _ := strconv.Atoi(f[0])
		dur, _ := strconv.Atoi(f[5])
		r := Recording{ID: id, Type: f[1], Title: f[2], DurationSec: dur, WavPath: local2pen(f[6]), Mp3Path: local2pen(f[7])}
		if t, err := time.ParseInLocation("2006:01:02 15:04:05", f[3], time.FixedZone("CST", 8*3600)); err == nil {
			r.Created = t.Format(time.RFC3339)
		}
		r.BSSIDs = wifiList(f[8])
		var tags []string
		json.Unmarshal([]byte(f[4]), &tags)
		for _, t := range tags {
			if n, err := strconv.Atoi(strings.TrimSuffix(strings.TrimSpace(t), "s")); err == nil {
				r.Marks = append(r.Marks, n)
			}
		}
		recs = append(recs, r)
	}
	return recs, nil
}

// wifiList turns ["aa:bb:cc:dd:ee:ff/-42", ...] into BSSIDs, strongest first.
func wifiList(s string) []string {
	var items []string
	json.Unmarshal([]byte(s), &items)
	type ap struct {
		mac  string
		rssi int
	}
	var aps []ap
	for _, it := range items {
		parts := strings.Split(strings.TrimSpace(it), "/")
		if len(parts) != 2 {
			continue
		}
		n, err := strconv.Atoi(parts[1])
		if err != nil {
			continue
		}
		aps = append(aps, ap{strings.ToLower(parts[0]), n})
	}
	for i := 1; i < len(aps); i++ {
		for j := i; j > 0 && aps[j].rssi > aps[j-1].rssi; j-- {
			aps[j], aps[j-1] = aps[j-1], aps[j]
		}
	}
	out := []string{}
	for _, a := range aps {
		out = append(out, a.mac)
	}
	return out
}

func local2pen(p string) string {
	if strings.HasPrefix(p, "/sdcard/") {
		return "/mnt" + p
	}
	return p
}

// ---------- upload state ----------

func uploadedSet() map[string]bool {
	m := map[string]bool{}
	b, _ := os.ReadFile(path.Join(home, "state", "uploaded"))
	for _, l := range strings.Split(string(b), "\n") {
		if l = strings.TrimSpace(l); l != "" {
			m[l] = true
		}
	}
	return m
}

func markUploaded(wav string) {
	f, err := os.OpenFile(path.Join(home, "state", "uploaded"), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err == nil {
		fmt.Fprintln(f, wav)
		f.Close()
	}
}

func uploadNew(recs []Recording) int {
	if b, charging := battery(); b > 0 && b < 15 && !charging {
		return 0 // keep the battery for recording
	}
	if recordingBusy(recs) {
		return 0 // never compete with a recording in progress for the SD card or CPU; go on once it's saved
	}
	done := uploadedSet()
	n := 0
	for _, r := range recs {
		// Duration 0 = still being recorded: the pen adds the row when recording starts and fills in the length on save.
		if done[r.WavPath] || r.DurationSec <= 0 || r.DurationSec < cfg.MinDurationSec {
			continue
		}
		st, err := os.Stat(local(r.WavPath))
		if err != nil || time.Since(st.ModTime()) < time.Minute {
			continue // missing, or still being written
		}
		if err := uploadRecording(r, st.Size()); err != nil {
			logf("upload %s: %v", r.Title, err)
			continue
		}
		markUploaded(r.WavPath)
		logf("uploaded %s (%ds)", r.Title, r.DurationSec)
		n++
	}
	return n
}

// recordingBusy: some .wav in the recordings folders was written within the last minute, i.e. the pen is
// recording (or just saving) right now.
func recordingBusy(recs []Recording) bool {
	dirs := map[string]bool{}
	for _, r := range recs {
		dirs[path.Dir(local(r.WavPath))] = true
	}
	for d := range dirs {
		entries, _ := os.ReadDir(d)
		for _, e := range entries {
			if !strings.HasSuffix(strings.ToLower(e.Name()), ".wav") {
				continue
			}
			if info, err := e.Info(); err == nil && time.Since(info.ModTime()) < time.Minute {
				return true
			}
		}
	}
	return false
}

// ---------- local files and deletes ----------

type fileReport struct {
	ClientKey   string `json:"client_key"`
	Filename    string `json:"filename"`
	Title       string `json:"title"`
	Type        string `json:"type"`
	Size        int64  `json:"size"`
	DurationSec int    `json:"duration_sec"`
	Created     string `json:"created"`
	Uploaded    bool   `json:"uploaded"`
}

// reportFiles tells the server every recording still on the pen and whether the pen considers it uploaded, so
// the server can show the pen's contents and tell which files it already holds.
func reportFiles(recs []Recording) error {
	done := uploadedSet()
	files := []fileReport{}
	for _, r := range recs {
		st, err := os.Stat(local(r.WavPath))
		if err != nil {
			continue // gone from the pen (deleted, or never written)
		}
		files = append(files, fileReport{
			ClientKey: r.WavPath, Filename: path.Base(r.WavPath), Title: r.Title, Type: r.Type,
			Size: st.Size(), DurationSec: r.DurationSec, Created: r.Created, Uploaded: done[r.WavPath],
		})
	}
	return postJSON("/api/device/files", map[string]any{"sn": sn, "files": files}, nil)
}

// applyDeletes frees the space taken by the files the server asked to remove and reports what happened. The
// server only asks for files it already holds in full; the pen's own database is left alone.
func applyDeletes(recs []Recording, keys []string) {
	if len(keys) == 0 {
		return
	}
	byKey := map[string]Recording{}
	for _, r := range recs {
		byKey[r.WavPath] = r
	}
	deleted := []string{}
	failed := []map[string]string{}
	for _, k := range keys {
		r, known := byKey[k]
		if !known {
			deleted = append(deleted, k) // already gone from the pen
			continue
		}
		if err := os.Remove(local(r.WavPath)); err != nil && !os.IsNotExist(err) {
			logf("delete %s: %v", r.Title, err)
			failed = append(failed, map[string]string{"client_key": k, "error": err.Error()})
			continue
		}
		if r.Mp3Path != "" {
			os.Remove(local(r.Mp3Path)) // best effort: the wav is what holds the space
		}
		deleted = append(deleted, k)
		logf("deleted %s (%s)", r.Title, k)
	}
	if err := postJSON("/api/device/files/deleted", map[string]any{"sn": sn, "deleted": deleted, "failed": failed}, nil); err != nil {
		logf("delete ack: %v", err)
	}
}

// ---------- server API ----------

// No fixed overall timeout (a long recording on slow WiFi can take a while); instead a request is dropped when
// it stops making progress — e.g. WiFi went away or the pen slept mid-upload.
var client = &http.Client{Transport: &http.Transport{
	Proxy:                 http.ProxyFromEnvironment,
	DialContext:           (&net.Dialer{Timeout: 20 * time.Second, KeepAlive: 30 * time.Second}).DialContext,
	TLSHandshakeTimeout:   20 * time.Second,
	ResponseHeaderTimeout: 2 * time.Minute,
	IdleConnTimeout:       90 * time.Second,
}}

var stallLimit = 90 * time.Second // var so tests can shorten it

// retryBackoff: the wait before retry n is n * retryBackoff; a var so tests don't sit through it.
var retryBackoff = 5 * time.Second

// progressReader remembers when the request body was last read, i.e. when bytes last went out.
type progressReader struct {
	r    io.Reader
	mu   sync.Mutex
	last time.Time
}

func (p *progressReader) Read(b []byte) (int, error) {
	n, err := p.r.Read(b)
	if n > 0 {
		p.mu.Lock()
		p.last = time.Now()
		p.mu.Unlock()
	}
	return n, err
}

func (p *progressReader) idle() time.Duration {
	p.mu.Lock()
	defer p.mu.Unlock()
	return time.Since(p.last)
}

// apiError is a reply the server refused. offset is what the server has received so far (409), -1 when unknown.
type apiError struct {
	code   int
	msg    string
	offset int64
}

func (e apiError) Error() string { return fmt.Sprintf("HTTP %d: %s", e.code, e.msg) }

// call sends one API request, retrying network errors and 5xx replies; 4xx comes back at once.
func call(method, p string, body io.ReadSeeker, size int64, ctype string, hdr map[string]string, out any) error {
	var last error
	for attempt := 0; attempt < 3; attempt++ {
		if attempt > 0 {
			time.Sleep(time.Duration(attempt) * retryBackoff)
		}
		var r io.Reader = http.NoBody
		if body != nil {
			if _, err := body.Seek(0, io.SeekStart); err != nil {
				return err
			}
			r = body
		}
		err := callOnce(method, p, r, size, ctype, hdr, out)
		if err == nil {
			return nil
		}
		last = err
		if ae, ok := err.(apiError); ok && ae.code < 500 {
			return last // wrong key, bad request or a stale offset: retrying the same thing won't help
		}
	}
	return last
}

func callOnce(method, p string, body io.Reader, size int64, ctype string, hdr map[string]string, out any) error {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	pr := &progressReader{r: body, last: time.Now()}
	done := make(chan struct{})
	defer close(done)
	go func() { // stall watchdog
		t := time.NewTicker(5 * time.Second)
		defer t.Stop()
		for {
			select {
			case <-done:
				return
			case <-t.C:
				if pr.idle() > stallLimit {
					cancel()
					return
				}
			}
		}
	}()

	req, err := http.NewRequestWithContext(ctx, method, cfg.ServerURL+p, pr)
	if err != nil {
		return err
	}
	req.ContentLength = size
	req.Header.Set("X-API-Key", cfg.APIKey)
	if ctype != "" {
		req.Header.Set("Content-Type", ctype)
	}
	for k, v := range hdr {
		req.Header.Set(k, v)
	}
	resp, err := client.Do(req)
	if err != nil {
		if ctx.Err() != nil {
			return fmt.Errorf("no progress for %v, gave up", stallLimit)
		}
		return err
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		ae := apiError{code: resp.StatusCode, msg: strings.TrimSpace(string(raw)), offset: -1}
		var e struct {
			Detail string `json:"detail"`
			Offset *int64 `json:"offset"`
		}
		if json.Unmarshal(raw, &e) == nil {
			if e.Detail != "" {
				ae.msg = e.Detail
			}
			if e.Offset != nil {
				ae.offset = *e.Offset
			}
		}
		return ae
	}
	if out != nil && len(raw) > 0 {
		if err := json.Unmarshal(raw, out); err != nil {
			return fmt.Errorf("bad reply from %s: %v", p, err)
		}
	}
	return nil
}

func getJSON(p string, out any) error {
	return call("GET", p, nil, 0, "", nil, out)
}

func postJSON(p string, payload any, out any) error {
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	return call("POST", p, bytes.NewReader(data), int64(len(data)), "application/json", nil, out)
}

// ---------- heartbeat and clock ----------

type heartbeatPayload struct {
	SN           string `json:"sn"`
	Version      string `json:"version"`
	Battery      int    `json:"battery"`
	Charging     bool   `json:"charging"`
	FreeBytes    int64  `json:"free_bytes"`
	SSID         string `json:"ssid"`
	BSSID        string `json:"bssid"`
	Firmware     string `json:"firmware"`
	ClockStatus  string `json:"clock_status"`
	DeviceTimeMs int64  `json:"device_time_ms"`
}

type statusItem struct {
	ClientKey string `json:"client_key"`
	Title     string `json:"title"`
	Status    string `json:"status"`
	Error     string `json:"error_message"`
}

type heartbeatReply struct {
	ServerTimeMs int64 `json:"server_time_ms"`
	Config       struct {
		IntervalSec    int   `json:"intervalSec"`
		HeartbeatSec   int   `json:"heartbeatSec"`
		MinDurationSec int   `json:"minDurationSec"`
		ChunkBytes     int64 `json:"chunkBytes"`
	} `json:"config"`
	Recordings []statusItem `json:"recordings"`
	Deletes    []string     `json:"deletes"`
}

var (
	statusMu   sync.Mutex
	statusSeen = map[string]string{}
)

func heartbeat() error {
	b, charging := battery()
	var reply heartbeatReply
	err := postJSON("/api/device/heartbeat", heartbeatPayload{
		SN: sn, Version: version, Battery: b, Charging: charging, FreeBytes: freeBytes(),
		SSID: ssid(), BSSID: strings.ToLower(wpaField("bssid")), Firmware: firmware(),
		ClockStatus: readTrim(path.Join(syncDir, "clock_status")), DeviceTimeMs: time.Now().UnixMilli(),
	}, &reply)
	if err != nil {
		return err
	}
	syncClock(reply.ServerTimeMs)
	if c := reply.Config; c.IntervalSec > 0 && c.HeartbeatSec > 0 {
		cfg.IntervalSec, cfg.HeartbeatSec, cfg.MinDurationSec = c.IntervalSec, c.HeartbeatSec, c.MinDurationSec
		if c.ChunkBytes > 0 {
			cfg.ChunkBytes = c.ChunkBytes
		}
	}
	noteStatuses(reply.Recordings)
	if len(reply.Deletes) > 0 {
		recs, err := recordingsFresh(0)
		if err != nil {
			logf("deletes: %v", err)
			return nil
		}
		applyDeletes(recs, reply.Deletes)
	}
	return nil
}

// setClock sets the system clock and writes it back to the hardware clock; a var so tests can watch it
// without touching the machine they run on.
var setClock = func(epoch int64) error {
	if out, err := exec.Command("date", "-s", fmt.Sprintf("@%d", epoch)).CombinedOutput(); err != nil {
		return fmt.Errorf("date: %v %s", err, strings.TrimSpace(string(out)))
	}
	if out, err := exec.Command("hwclock", "-w", "-u").CombinedOutput(); err != nil {
		logf("hwclock: %v %s", err, strings.TrimSpace(string(out)))
	}
	return nil
}

// clockStepLimit: smaller differences are left alone, a pen that is a few seconds off records fine.
const clockStepLimit = 30 * time.Second

// syncClock steps the pen's clock when it is far from the server's. The pen has no RTC battery: after a full
// discharge it wakes up in the past, and recordings made before a sync would otherwise be filed under the
// wrong date. e1sync.sh keeps its own bookkeeping of clock steps (state/clock_steps) and skips NTP while this
// program has a server to ask.
func syncClock(serverMs int64) {
	if serverMs <= 0 {
		return
	}
	skew := time.Duration(serverMs-time.Now().UnixMilli()) * time.Millisecond
	if skew < clockStepLimit && skew > -clockStepLimit {
		markClock("synced")
		return
	}
	if err := setClock(serverMs / 1000); err != nil {
		logf("clock sync failed: %v", err)
		return
	}
	logf("clock stepped by %v to match the server", skew.Round(time.Second))
	markClock("synced")
	os.MkdirAll(syncDir, 0o755)
	os.WriteFile(path.Join(syncDir, "last_good"), []byte(strconv.FormatInt(serverMs/1000, 10)+"\n"), 0o644)
}

func markClock(status string) {
	f := path.Join(syncDir, "clock_status")
	if readTrim(f) == status {
		return
	}
	os.MkdirAll(syncDir, 0o755)
	if os.WriteFile(f, []byte(status+"\n"), 0o644) == nil {
		logf("clock status: %s", status)
	}
}

// noteStatuses logs every recording whose state changed since the last beat.
func noteStatuses(items []statusItem) {
	statusMu.Lock()
	defer statusMu.Unlock()
	for _, it := range items {
		if statusSeen[it.ClientKey] == it.Status {
			continue
		}
		statusSeen[it.ClientKey] = it.Status
		if it.Error != "" {
			logf("%s: %s (%s)", it.Title, it.Status, it.Error)
		} else {
			logf("%s: %s", it.Title, it.Status)
		}
	}
}

// fetchStatuses asks the server for the state of everything this pen uploaded.
func fetchStatuses() ([]statusItem, error) {
	var items []statusItem
	err := getJSON("/api/device/recordings?sn="+url.QueryEscape(sn)+"&limit=100", &items)
	return items, err
}

// ---------- resumable upload ----------

type uploadState struct {
	UploadID    string `json:"upload_id"`
	Status      string `json:"status"`
	Offset      int64  `json:"offset"`
	TotalSize   int64  `json:"total_size"`
	ChunkSize   int64  `json:"chunk_size"`
	RecordingID *int64 `json:"recording_id"`
}

func uploadRecording(r Recording, size int64) error {
	var st uploadState
	err := postJSON("/api/device/uploads/init", map[string]any{
		"sn": sn, "client_key": r.WavPath, "filename": path.Base(r.WavPath), "size": size,
		"title": r.Title, "type": r.Type, "created": r.Created, "duration_sec": r.DurationSec,
		"marks": r.Marks, "bssids": r.BSSIDs,
	}, &st)
	if err != nil {
		return err
	}
	if st.Status == "completed" {
		return nil // the server already has this file (the pen's own note was lost)
	}
	if st.UploadID == "" {
		return fmt.Errorf("server gave no upload id")
	}

	f, err := os.Open(local(r.WavPath))
	if err != nil {
		return err
	}
	defer f.Close()

	chunk := cfg.ChunkBytes
	if st.ChunkSize > 0 && st.ChunkSize < chunk {
		chunk = st.ChunkSize
	}
	buf := make([]byte, chunk)
	offset, stuck := st.Offset, 0
	for offset < size {
		n := chunk
		if size-offset < n {
			n = size - offset
		}
		if _, err := f.ReadAt(buf[:n], offset); err != nil && err != io.EOF {
			return err
		}
		var reply struct {
			Offset int64 `json:"offset"`
		}
		hdr := map[string]string{"X-Offset": strconv.FormatInt(offset, 10)}
		err := call("PATCH", "/api/device/uploads/"+st.UploadID, bytes.NewReader(buf[:n]), n, "application/octet-stream", hdr, &reply)
		if err != nil {
			if ae, ok := err.(apiError); ok && ae.offset >= 0 {
				if stuck++; stuck > 5 {
					return err // the server keeps refusing this offset: don't spin forever
				}
				offset = ae.offset // the server says where to continue
				continue
			}
			if stuck++; stuck > 5 {
				return err
			}
			p, perr := progress(st.UploadID)
			if perr != nil {
				return err
			}
			logf("upload %s interrupted at %d, resuming", r.Title, p)
			offset = p
			continue
		}
		if reply.Offset <= offset {
			if stuck++; stuck > 5 {
				return fmt.Errorf("upload made no progress at %d", offset)
			}
		} else {
			stuck = 0
		}
		offset = reply.Offset
	}

	var done uploadState
	if err := postJSON("/api/device/uploads/"+st.UploadID+"/complete", map[string]any{}, &done); err != nil {
		return err
	}
	if done.Status != "completed" {
		return fmt.Errorf("complete returned %q", done.Status)
	}
	if items, err := fetchStatuses(); err == nil {
		noteStatuses(items)
	}
	return nil
}

// progress asks how much of an upload the server has, so an interrupted upload resumes instead of restarting.
func progress(uploadID string) (int64, error) {
	var st uploadState
	if err := getJSON("/api/device/uploads/"+uploadID, &st); err != nil {
		return 0, err
	}
	return st.Offset, nil
}

// ---------- housekeeping ----------

func singleInstance() bool {
	pidFile := env("E1WIFI_PIDFILE", "/tmp/e1wifi.pid")
	if b, err := os.ReadFile(pidFile); err == nil {
		if pid, _ := strconv.Atoi(strings.TrimSpace(string(b))); pid > 0 && syscall.Kill(pid, 0) == nil {
			if cmd, _ := os.ReadFile(fmt.Sprintf("/proc/%d/cmdline", pid)); strings.Contains(string(cmd), "e1wifi") {
				return false
			}
		}
	}
	os.WriteFile(pidFile, []byte(strconv.Itoa(os.Getpid())), 0o644)
	return true
}

func logf(format string, a ...any) {
	if logFile == nil {
		return
	}
	logMu.Lock()
	defer logMu.Unlock()
	if st, err := logFile.Stat(); err == nil && st.Size() > 256*1024 {
		logFile.Truncate(0)
		logFile.Seek(0, io.SeekStart)
	}
	fmt.Fprintf(logFile, "%s %s\n", time.Now().Format("2006-01-02 15:04:05"), fmt.Sprintf(format, a...))
}
