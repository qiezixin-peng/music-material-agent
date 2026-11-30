package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/guohuiyuan/music-lib/kugou"
	"github.com/guohuiyuan/music-lib/kuwo"
	"github.com/guohuiyuan/music-lib/model"
	"github.com/guohuiyuan/music-lib/netease"
	"github.com/guohuiyuan/music-lib/qq"
	soda "music-material-agent/soda-agent-helper/sodafork"
)

type request struct {
	Operation   string     `json:"operation"`
	Cookie      string     `json:"cookie"`
	Query       string     `json:"query,omitempty"`
	Platform    string     `json:"platform,omitempty"`
	AlbumID     string     `json:"album_id,omitempty"`
	Song        *songInput `json:"song,omitempty"`
	StagingRoot string     `json:"staging_root,omitempty"`
	OutputPath  string     `json:"output_path,omitempty"`
}

type songInput struct {
	ID       string            `json:"id"`
	Name     string            `json:"name,omitempty"`
	Artist   string            `json:"artist,omitempty"`
	Album    string            `json:"album,omitempty"`
	AlbumID  string            `json:"album_id,omitempty"`
	Duration int               `json:"duration,omitempty"`
	Cover    string            `json:"cover,omitempty"`
	Extra    map[string]string `json:"extra,omitempty"`
}

type candidate struct {
	ID                 string            `json:"id"`
	Name               string            `json:"name"`
	Artist             string            `json:"artist"`
	Album              string            `json:"album"`
	AlbumID            string            `json:"album_id,omitempty"`
	Duration           int               `json:"duration,omitempty"`
	Size               int64             `json:"size,omitempty"`
	Bitrate            int               `json:"bitrate,omitempty"`
	Cover              string            `json:"cover,omitempty"`
	SongURL            string            `json:"song_url,omitempty"`
	AlbumURL           string            `json:"album_url,omitempty"`
	ArtistIDs          []string          `json:"artist_ids,omitempty"`
	ArtistHomepageURLs []string          `json:"artist_homepage_urls,omitempty"`
	ReleaseDate         int64             `json:"release_date,omitempty"`
	ReleaseCompanyRaw   string            `json:"release_company_raw,omitempty"`
	ReleaseCompanyKind  string            `json:"release_company_kind,omitempty"`
	AlbumDescriptionRaw string            `json:"album_description_raw,omitempty"`
	Extra               map[string]string `json:"extra,omitempty"`
	IsVIP              bool              `json:"is_vip,omitempty"`
}

type response struct {
	Status        string         `json:"status"`
	Candidates    []candidate    `json:"candidates,omitempty"`
	AlbumMetadata *albumMetadata `json:"album_metadata,omitempty"`
	Tracks        []albumTrack   `json:"tracks,omitempty"`
	Path          string         `json:"path,omitempty"`
	Bytes         int64          `json:"bytes,omitempty"`
	Lyric         string         `json:"lyric,omitempty"`
	Error         string         `json:"error,omitempty"`
}

type albumTrack struct {
	ID       string            `json:"id"`
	Name     string            `json:"name"`
	Artists  string            `json:"artists"`
	Album    string            `json:"album"`
	AlbumID  string            `json:"album_id"`
	Duration int               `json:"duration"`
	Cover    string            `json:"cover"`
	Extra    map[string]string `json:"extra"`
}

type albumMetadata struct {
	Platform           string   `json:"platform"`
	AlbumID            string   `json:"album_id"`
	AlbumName          string   `json:"album_name,omitempty"`
	CoverURL           string   `json:"cover_url,omitempty"`
	DescriptionRaw     string   `json:"description_raw,omitempty"`
	TrackCount         int      `json:"track_count"`
	PlayCount          int      `json:"play_count"`
	CreatorRaw         string   `json:"creator_raw,omitempty"`
	ArtistIDs          []string `json:"artist_ids,omitempty"`
	CanonicalURL       string   `json:"canonical_url,omitempty"`
	ReleaseDate        string   `json:"release_date,omitempty"`
	ReleaseCompanyRaw  string   `json:"release_company_raw,omitempty"`
	ReleaseCompanyKind string   `json:"release_company_kind,omitempty"`
	DateSource         string   `json:"date_source,omitempty"`
	CompanySource      string   `json:"company_source,omitempty"`
}

var (
	headerCredentialPattern = regexp.MustCompile(`(?im)\b(cookie|set-cookie|authorization|proxy-authorization)\s*:\s*[^\r\n]+`)
	credentialPattern       = regexp.MustCompile(`(?i)\b(token|password|secret|api[_-]?key|access[_-]?key)(\s*[=:]\s*)[^\s,;]+`)
	urlPattern              = regexp.MustCompile(`https?://[^\s"'<>]+`)
	numericIDPattern        = regexp.MustCompile(`^[0-9]+$`)
)

func main() {
	var req request
	if err := json.NewDecoder(os.Stdin).Decode(&req); err != nil {
		write(response{Status: "INVALID_REQUEST", Error: "invalid JSON request"})
		return
	}

	client := soda.New(req.Cookie)
	switch strings.ToLower(strings.TrimSpace(req.Operation)) {
	case "search":
		write(search(client, strings.TrimSpace(req.Query)))
	case "resolve":
		write(resolve(client, req.Song))
	case "lyric":
		write(lyric(client, req.Song))
	case "album_metadata":
		write(resolveAlbumMetadata(strings.TrimSpace(req.Platform), strings.TrimSpace(req.AlbumID)))
	case "download":
		write(download(client, req.Song, strings.TrimSpace(req.StagingRoot), strings.TrimSpace(req.OutputPath)))
	default:
		write(response{Status: "INVALID_REQUEST", Error: "unsupported operation"})
	}
}

func lyric(client *soda.Soda, input *songInput) response {
	if input == nil || strings.TrimSpace(input.ID) == "" {
		return response{Status: "INVALID_REQUEST", Error: "song id is required"}
	}
	song := &model.Song{ID: input.ID, Source: "soda", Extra: input.Extra}
	value, err := client.GetLyrics(song)
	if err != nil {
		return response{Status: "LYRIC_UNAVAILABLE", Error: safeError(err)}
	}
	if strings.TrimSpace(value) == "" {
		return response{Status: "LYRIC_UNAVAILABLE", Error: "Soda returned no lyric"}
	}
	return response{Status: "OK", Lyric: value}
}

func normalizeAlbumDate(value string) string {
	value = strings.TrimSpace(value)
	if value == "" {
		return ""
	}
	if number, err := strconv.ParseInt(value, 10, 64); err == nil && number > 0 {
		if number > 10_000_000_000 {
			number /= 1000
		}
		return time.Unix(number, 0).In(time.FixedZone("UTC+8", 8*60*60)).Format("2006-01-02")
	}
	// Match two-digit days before the single-digit alternative and require a
	// boundary. Otherwise a value such as 2020-04-30 is prematurely accepted as
	// 2020-04-3.
	datePattern := regexp.MustCompile(`(?m)(19\d{2}|20\d{2})[-/.年](1[0-2]|0?[1-9])[-/.月](3[01]|[12]\d|0?[1-9])(?:日|\b)`)
	matched := datePattern.FindStringSubmatch(value)
	if len(matched) != 4 {
		return ""
	}
	parsed, err := time.Parse("2006-1-2", matched[1]+"-"+matched[2]+"-"+matched[3])
	if err != nil {
		return ""
	}
	return parsed.Format("2006-01-02")
}

func resolveAlbumMetadata(platform string, albumID string) response {
	if albumID == "" {
		return response{Status: "INVALID_REQUEST", Error: "album_id is required"}
	}
	var album *model.Playlist
	var songs []model.Song
	var err error
	switch platform {
	case "soda":
		album, songs, err = soda.New("").ParseAlbum("https://www.qishui.com/album/" + albumID)
	case "netease":
		album, songs, err = netease.ParseAlbum("https://music.163.com/#/album?id=" + albumID)
	case "qq":
		album, songs, err = qq.ParseAlbum("https://y.qq.com/n/ryqq/albumDetail/" + albumID)
	case "kugou":
		album, songs, err = kugou.ParseAlbum("https://www.kugou.com/album/" + albumID + ".html")
	case "kuwo":
		album, songs, err = kuwo.ParseAlbum("https://www.kuwo.cn/album_detail/" + albumID)
	default:
		return response{Status: "INVALID_REQUEST", Error: "unsupported album platform"}
	}
	if err != nil {
		return response{Status: "ALBUM_METADATA_UNAVAILABLE", Error: safeError(err)}
	}
	if album == nil {
		return response{Status: "ALBUM_METADATA_UNAVAILABLE", Error: "platform returned no album metadata"}
	}
	extra := album.Extra
	artistIDs := splitIDs(extra["artist_ids"])
	for _, song := range songs {
		for _, key := range []string{"artist_ids", "artist_id", "author_id", "singer_id"} {
			artistIDs = appendUnique(artistIDs, splitIDs(song.Extra[key])...)
		}
	}
	dateValue := strings.TrimSpace(extra["publish_time"])
	if dateValue == "" {
		dateValue = strings.TrimSpace(extra["release_date"])
	}
	date := normalizeAlbumDate(dateValue)
	company := strings.TrimSpace(extra["company"])
	companyKind := "platform_company"
	if platform == "soda" {
		company, companyKind = extractSodaAlbumCompany(extra, album.Description)
	}
	metadata := &albumMetadata{
		Platform: platform, AlbumID: albumID, AlbumName: strings.TrimSpace(album.Name),
		CoverURL: strings.TrimSpace(album.Cover), DescriptionRaw: strings.TrimSpace(album.Description),
		TrackCount: album.TrackCount, PlayCount: album.PlayCount,
		CreatorRaw: strings.TrimSpace(album.Creator), ArtistIDs: artistIDs, CanonicalURL: strings.TrimSpace(album.Link),
		ReleaseDate: date,
	}
	if date != "" {
		metadata.DateSource = platform + ".album_detail.publish_time"
	}
	if company != "" {
		metadata.ReleaseCompanyRaw = company
		metadata.ReleaseCompanyKind = companyKind
		metadata.CompanySource = platform + ".album_detail.company"
	}
	tracks := make([]albumTrack, 0, len(songs))
	for _, song := range songs {
		tracks = append(tracks, albumTrack{ID: song.ID, Name: song.Name, Artists: song.Artist,
			Album: song.Album, AlbumID: song.AlbumID, Duration: song.Duration, Cover: song.Cover, Extra: song.Extra})
	}
	return response{Status: "OK", AlbumMetadata: metadata, Tracks: tracks}
}

func appendUnique(values []string, candidates ...string) []string {
	seen := make(map[string]struct{}, len(values)+len(candidates))
	for _, value := range values {
		seen[value] = struct{}{}
	}
	for _, value := range candidates {
		if value = strings.TrimSpace(value); value == "" {
			continue
		}
		if _, ok := seen[value]; ok {
			continue
		}
		seen[value] = struct{}{}
		values = append(values, value)
	}
	return values
}

func search(client *soda.Soda, query string) response {
	if query == "" {
		return response{Status: "INVALID_REQUEST", Error: "query is required"}
	}
	songs, err := client.Search(query)
	if err != nil {
		return response{Status: "SEARCH_UNAVAILABLE", Error: safeError(err)}
	}
	items := make([]candidate, 0, len(songs))
	for _, song := range songs {
		items = append(items, candidateFromSong(song))
	}
	return response{Status: "OK", Candidates: items}
}

func resolve(client *soda.Soda, input *songInput) response {
	if input == nil || !numericIDPattern.MatchString(strings.TrimSpace(input.ID)) {
		return response{Status: "INVALID_REQUEST", Error: "numeric soda song id is required"}
	}
	song, err := client.Parse("https://www.qishui.com/track/" + strings.TrimSpace(input.ID))
	if err != nil {
		return response{Status: "RESOLVE_UNAVAILABLE", Error: safeError(err)}
	}
	if song == nil || strings.TrimSpace(song.ID) == "" {
		return response{Status: "RESOLVE_UNAVAILABLE", Error: "Soda returned no track metadata"}
	}
	item := candidateFromSong(*song)
	enrichCandidateFromAlbum(client, &item)
	return response{Status: "OK", Candidates: []candidate{item}}
}

func parseSodaCopyrightNotice(text string) (string, string) {
	trimmed := strings.TrimSpace(text)
	if trimmed == "" {
		return "", ""
	}
	cIdx := strings.LastIndex(trimmed, "©")
	pIdx := strings.LastIndex(trimmed, "℗")
	if cIdx < 0 && pIdx < 0 {
		return "", ""
	}
	markerIdx := cIdx
	markerLen := len("©")
	kind := "copyright_notice"
	if pIdx >= cIdx {
		markerIdx = pIdx
		markerLen = len("℗")
		kind = "phonographic_copyright_notice"
	}
	cleaned := strings.TrimSpace(strings.TrimLeft(trimmed[markerIdx+markerLen:], " \t\r\n©℗"))
	if cleaned == "" {
		return "", ""
	}
	return cleaned, kind
}

// extractSodaAlbumCompany normalizes Soda's copyright footer lines and company field
// so track enrichment and album metadata behave identically without mistaking
// album intro prose for a company name.
func extractSodaAlbumCompany(extra map[string]string, description string) (string, string) {
	if extra != nil {
		if rawPCLines := strings.TrimSpace(extra["pclines"]); rawPCLines != "" {
			var lines []string
			joined := rawPCLines
			if err := json.Unmarshal([]byte(rawPCLines), &lines); err == nil {
				joined = strings.TrimSpace(strings.Join(lines, " "))
			}
			if company, kind := parseSodaCopyrightNotice(joined); company != "" {
				return company, kind
			}
			if joined != "" && !strings.Contains(joined, "发行时间") {
				return joined, "platform_company"
			}
		}
		if company := strings.TrimSpace(extra["company"]); company != "" {
			return company, "platform_company"
		}
	}
	if company, kind := parseSodaCopyrightNotice(description); company != "" {
		return company, kind
	}
	return "", ""
}

// enrichCandidateFromAlbum follows the album ID exposed by the official track
// response.  Soda renders the release date, intro, and copyright/issuing company
// on the album detail page, not on the track search card.
func enrichCandidateFromAlbum(client *soda.Soda, item *candidate) {
	albumID := strings.TrimSpace(item.AlbumID)
	if albumID == "" {
		return
	}
	album, _, err := client.ParseAlbum("https://www.qishui.com/album/" + albumID)
	if err != nil || album == nil {
		return
	}
	if album.Extra != nil {
		item.ReleaseDate, _ = strconv.ParseInt(
			strings.TrimSpace(album.Extra["release_date"]), 10, 64,
		)
	}
	if desc := strings.TrimSpace(album.Description); desc != "" {
		item.AlbumDescriptionRaw = desc
	}
	company, kind := extractSodaAlbumCompany(album.Extra, album.Description)
	if company != "" {
		item.ReleaseCompanyRaw = company
		item.ReleaseCompanyKind = kind
	}
}

func candidateFromSong(song model.Song) candidate {
	artistIDs := splitIDs(song.Extra["artist_ids"])
	artistURLs := make([]string, 0, len(artistIDs))
	for _, id := range artistIDs {
		artistURLs = append(artistURLs, "luna://luna.com/artist/"+id)
	}
	albumURL := ""
	if strings.TrimSpace(song.AlbumID) != "" {
		albumURL = "https://www.qishui.com/album/" + strings.TrimSpace(song.AlbumID)
	}
	return candidate{
		ID: song.ID, Name: song.Name, Artist: song.Artist, Album: song.Album,
		AlbumID: song.AlbumID, Duration: song.Duration, Size: song.Size,
		Bitrate: song.Bitrate, Cover: song.Cover, SongURL: song.Link,
		AlbumURL: albumURL, ArtistIDs: artistIDs, ArtistHomepageURLs: artistURLs,
		Extra: song.Extra, IsVIP: song.IsVIP,
	}
}

func splitIDs(value string) []string {
	result := []string{}
	for _, item := range strings.Split(value, ",") {
		if item = strings.TrimSpace(item); item != "" {
			result = append(result, item)
		}
	}
	return result
}

func authorizedStagingPath(stagingRoot string, outputPath string) (string, error) {
	if stagingRoot == "" || outputPath == "" {
		return "", errors.New("staging_root and output_path are required")
	}
	if filepath.IsAbs(outputPath) || filepath.Clean(outputPath) == ".." || strings.HasPrefix(filepath.Clean(outputPath), ".."+string(filepath.Separator)) {
		return "", errors.New("output_path must be relative to staging_root")
	}
	root, err := filepath.Abs(stagingRoot)
	if err != nil {
		return "", errors.New("invalid staging_root")
	}
	if err := os.MkdirAll(root, 0o755); err != nil {
		return "", err
	}
	realRoot, err := filepath.EvalSymlinks(root)
	if err != nil {
		return "", err
	}
	target := filepath.Join(realRoot, filepath.Clean(outputPath))
	relative, err := filepath.Rel(realRoot, target)
	if err != nil || relative == ".." || strings.HasPrefix(relative, ".."+string(filepath.Separator)) {
		return "", errors.New("output_path escapes staging_root")
	}
	parent := filepath.Dir(target)
	for current := parent; current != realRoot; current = filepath.Dir(current) {
		if info, statErr := os.Lstat(current); statErr == nil && info.Mode()&os.ModeSymlink != 0 {
			return "", errors.New("output_path crosses a symbolic link")
		} else if statErr != nil && !os.IsNotExist(statErr) {
			return "", statErr
		}
		if filepath.Dir(current) == current {
			return "", errors.New("output_path escapes staging_root")
		}
	}
	if err := os.MkdirAll(parent, 0o755); err != nil {
		return "", err
	}
	realParent, err := filepath.EvalSymlinks(parent)
	if err != nil {
		return "", err
	}
	if rel, relErr := filepath.Rel(realRoot, realParent); relErr != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		return "", errors.New("output_path parent escapes staging_root")
	}
	if info, statErr := os.Lstat(target); statErr == nil && info.Mode()&os.ModeSymlink != 0 {
		return "", errors.New("output_path is a symbolic link")
	} else if statErr != nil && !os.IsNotExist(statErr) {
		return "", statErr
	}
	return target, nil
}

func download(client *soda.Soda, input *songInput, stagingRoot string, outputPath string) response {
	if input == nil || strings.TrimSpace(input.ID) == "" {
		return response{Status: "INVALID_REQUEST", Error: "song id is required"}
	}
	abs, err := authorizedStagingPath(stagingRoot, outputPath)
	if err != nil {
		return response{Status: "INVALID_REQUEST", Error: safeError(err)}
	}
	if err := os.MkdirAll(filepath.Dir(abs), 0o755); err != nil {
		return response{Status: "DOWNLOAD_FAILED", Error: safeError(err)}
	}
	if _, statErr := os.Lstat(abs); statErr == nil {
		return response{Status: "INVALID_REQUEST", Error: "output_path already exists"}
	} else if !os.IsNotExist(statErr) {
		return response{Status: "INVALID_REQUEST", Error: safeError(statErr)}
	}
	tempDir, err := os.MkdirTemp(filepath.Dir(abs), ".soda-download-")
	if err != nil {
		return response{Status: "DOWNLOAD_FAILED", Error: safeError(err)}
	}
	defer os.RemoveAll(tempDir)
	temporary := filepath.Join(tempDir, "payload.part")
	created, err := os.OpenFile(temporary, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return response{Status: "DOWNLOAD_FAILED", Error: safeError(err)}
	}
	if err := created.Close(); err != nil {
		return response{Status: "DOWNLOAD_FAILED", Error: safeError(err)}
	}
	song := &model.Song{
		ID: input.ID, Name: input.Name, Artist: input.Artist, Album: input.Album,
		AlbumID: input.AlbumID, Duration: input.Duration, Source: "soda",
		Cover: input.Cover, Extra: input.Extra,
	}
	if err := client.Download(song, temporary); err != nil {
		return response{Status: "DOWNLOAD_FAILED", Error: safeError(err)}
	}
	tempInfo, err := secureRegularFile(temporary, 1)
	if err != nil {
		return response{Status: "DOWNLOAD_FAILED", Error: safeError(err)}
	}
	rechecked, err := authorizedStagingPath(stagingRoot, outputPath)
	if err != nil || rechecked != abs {
		return response{Status: "DOWNLOAD_FAILED", Error: "staging destination changed during download"}
	}
	// A hard-link install is atomic and, unlike Rename on Unix, never replaces an
	// existing destination. The private temporary name is removed immediately.
	finalInfo, err := atomicInstallDownloadedFile(stagingRoot, outputPath, temporary, tempInfo)
	if err != nil {
		return response{Status: "DOWNLOAD_FAILED", Error: safeError(err)}
	}
	return response{Status: "DOWNLOADED", Path: abs, Bytes: finalInfo.Size()}
}

func secureRegularFile(path string, expectedLinks uint64) (os.FileInfo, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Mode()&os.ModeSymlink != 0 || fileIsReparsePoint(info) {
		return nil, errors.New("download path is not a regular non-reparse file")
	}
	opened, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer opened.Close()
	handleInfo, err := opened.Stat()
	if err != nil || !os.SameFile(info, handleInfo) {
		return nil, errors.New("download file changed during verification")
	}
	links, err := fileLinkCount(opened, handleInfo)
	if err != nil {
		return nil, err
	}
	if links != expectedLinks {
		return nil, fmt.Errorf("unexpected hard-link count: %d", links)
	}
	return handleInfo, nil
}

func safeError(err error) string {
	if err == nil {
		return ""
	}
	message := strings.TrimSpace(err.Error())
	if message == "" {
		message = errors.New("unknown error").Error()
	}
	message = headerCredentialPattern.ReplaceAllStringFunc(message, func(value string) string {
		name := strings.SplitN(value, ":", 2)[0]
		return name + ": [REDACTED]"
	})
	message = credentialPattern.ReplaceAllString(message, "$1$2[REDACTED]")
	message = urlPattern.ReplaceAllStringFunc(message, func(value string) string {
		parsed, parseErr := url.Parse(value)
		if parseErr != nil {
			return "[REDACTED URL]"
		}
		parsed.User = nil
		if parsed.RawQuery != "" {
			parsed.RawQuery = "[REDACTED]"
		}
		parsed.Fragment = ""
		return parsed.String()
	})
	if len(message) > 500 {
		message = message[:500]
	}
	return message
}

func write(value response) {
	encoder := json.NewEncoder(os.Stdout)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(value); err != nil {
		_, _ = fmt.Fprintln(os.Stderr, "response encoding failed")
	}
}
