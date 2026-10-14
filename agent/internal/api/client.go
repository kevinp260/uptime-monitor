package api

// MILESTONE 3. Make the tests pass:  go test ./internal/api/
// (contract_test.go already passes: it only checks the types in types.go.)

import (
	"context"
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
// Callers test for it with errors.Is(err, api.ErrUnauthorized).
var ErrUnauthorized = errors.New("server rejected the agent token (HTTP 401): check UPTIME_AGENT_TOKEN or issue a new one on the Agents page")

// StatusError is any other unexpected HTTP status from the server.
// Callers inspect it with errors.As(err, &statusErr).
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

// NewClient returns a client for the server at baseURL. GIVEN.
func NewClient(baseURL, token, userAgent string, httpClient *http.Client) *Client {
	return &Client{baseURL: strings.TrimRight(baseURL, "/"), token: token, userAgent: userAgent, http: httpClient}
}

// newRequest builds a request to path (e.g. "/api/agent/v1/config") with the headers
// every API call needs. GIVEN.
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

// FetchConfig downloads the agent configuration: GET /api/agent/v1/config.
//
// Pass the ETag from the previous successful call (or "" the first time) in an
// If-None-Match header. Then:
//
//	304 Not Modified -> notModified = true, newETag = the etag you sent, cfg empty
//	200 OK           -> decode the JSON body into cfg (json.NewDecoder(resp.Body).Decode),
//	                    newETag = the response's ETag header;
//	                    a SchemaVersion other than 1 is an error ("update the agent")
//	anything else    -> statusError(resp)
//
// Always close the body: `defer resp.Body.Close()` right after a successful Do.
func (c *Client) FetchConfig(ctx context.Context, etag string) (cfg Config, newETag string, notModified bool, err error) {
	// TODO(milestone 3)
	return Config{}, "", false, errors.New("FetchConfig is not implemented yet")
}

// SubmitResults sends a batch of results: POST /api/agent/v1/results with a JSON
// body {"results": [...]} (json.Marshal a ResultsRequest, wrap it in bytes.NewReader,
// set Content-Type: application/json).
//
// An empty batch sends nothing and returns a zero ResultsResponse.
// 200 OK -> decode the ResultsResponse. Anything else -> statusError(resp).
// A nil error means the server processed the batch; individual results may still be
// listed in Rejected (they are invalid and must not be retried).
func (c *Client) SubmitResults(ctx context.Context, results []Result) (ResultsResponse, error) {
	// TODO(milestone 3)
	return ResultsResponse{}, errors.New("SubmitResults is not implemented yet")
}

// statusError turns a non-OK response into an error: ErrUnauthorized for 401,
// otherwise a *StatusError with the code and the first ~300 bytes of the body
// (io.LimitReader + io.ReadAll), trimmed of surrounding whitespace.
func statusError(resp *http.Response) error {
	// TODO(milestone 3)
	return errors.New("statusError is not implemented yet")
}
