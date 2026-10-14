package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
)

// SchemaVersion is the config format this agent understands.
const SchemaVersion = 1

// ErrUnauthorized means the server rejected the token (HTTP 401). Retrying will not
// help: the token is wrong, was replaced, or the agent was disabled.
var ErrUnauthorized = errors.New("server rejected the agent token (HTTP 401): check UPTIME_AGENT_TOKEN or issue a new one on the Agents page")

// StatusError is any other unexpected HTTP status from the server.
type StatusError struct {
	StatusCode int
	Body       string // the start of the response body, for logs
}

func (e *StatusError) Error() string {
	return fmt.Sprintf("server returned HTTP %d: %s", e.StatusCode, e.Body)
}

// Client calls the Uptime Monitor agent API.
type Client struct {
	baseURL   string
	token     string
	userAgent string
	http      *http.Client
}

// NewClient returns a client for the server at baseURL (no trailing slash).
func NewClient(baseURL, token, userAgent string, httpClient *http.Client) *Client {
	return &Client{baseURL: strings.TrimRight(baseURL, "/"), token: token, userAgent: userAgent, http: httpClient}
}

func (c *Client) newRequest(ctx context.Context, method, path string, body io.Reader) (*http.Request, error) {
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("User-Agent", c.userAgent)
	req.Header.Set("Accept", "application/json")
	return req, nil
}

// FetchConfig downloads the agent configuration.
//
// Pass the ETag from the previous successful call (or "" the first time). If nothing
// changed, the server answers 304 Not Modified: notModified is true and cfg is empty.
func (c *Client) FetchConfig(ctx context.Context, etag string) (cfg Config, newETag string, notModified bool, err error) {
	req, err := c.newRequest(ctx, http.MethodGet, "/api/agent/v1/config", nil)
	if err != nil {
		return Config{}, "", false, err
	}
	if etag != "" {
		req.Header.Set("If-None-Match", etag)
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return Config{}, "", false, err
	}
	defer resp.Body.Close()

	switch resp.StatusCode {
	case http.StatusNotModified:
		return Config{}, etag, true, nil
	case http.StatusOK:
		if err := json.NewDecoder(resp.Body).Decode(&cfg); err != nil {
			return Config{}, "", false, fmt.Errorf("decoding config: %w", err)
		}
		if cfg.SchemaVersion != SchemaVersion {
			return Config{}, "", false, fmt.Errorf("unsupported schema_version %d (this agent understands %d): update the agent", cfg.SchemaVersion, SchemaVersion)
		}
		return cfg, resp.Header.Get("ETag"), false, nil
	default:
		return Config{}, "", false, statusError(resp)
	}
}

// SubmitResults sends a batch of results. An empty batch sends nothing.
//
// A nil error means the server processed the batch; individual results may still be
// listed in ResultsResponse.Rejected (they are invalid and should not be retried).
func (c *Client) SubmitResults(ctx context.Context, results []Result) (ResultsResponse, error) {
	if len(results) == 0 {
		return ResultsResponse{}, nil
	}
	body, err := json.Marshal(ResultsRequest{Results: results})
	if err != nil {
		return ResultsResponse{}, err
	}
	req, err := c.newRequest(ctx, http.MethodPost, "/api/agent/v1/results", bytes.NewReader(body))
	if err != nil {
		return ResultsResponse{}, err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return ResultsResponse{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return ResultsResponse{}, statusError(resp)
	}
	var out ResultsResponse
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return ResultsResponse{}, fmt.Errorf("decoding results response: %w", err)
	}
	return out, nil
}

func statusError(resp *http.Response) error {
	if resp.StatusCode == http.StatusUnauthorized {
		return ErrUnauthorized
	}
	snippet, _ := io.ReadAll(io.LimitReader(resp.Body, 300))
	return &StatusError{StatusCode: resp.StatusCode, Body: strings.TrimSpace(string(snippet))}
}
