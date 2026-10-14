// Package check performs one HTTP check of one monitor, like the built-in Python checker.
package check

import (
	"context"
	"net/http"
	"net/url"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

// Options are the server-wide settings from the agent config.
type Options struct {
	UserAgent       string // sent to monitored sites
	MaxRedirects    int    // e.g. 10
	ContentMaxBytes int    // read at most this much body for content checks
	AllowPrivate    bool   // see NewHTTPClient
}

// OptionsFromConfig copies the relevant fields of the server config.
func OptionsFromConfig(cfg api.Config) Options {
	return Options{
		UserAgent:       cfg.UserAgent,
		MaxRedirects:    cfg.MaxRedirects,
		ContentMaxBytes: cfg.ContentMaxBytes,
		AllowPrivate:    cfg.AllowPrivateTargets,
	}
}

// redirectStatuses are the codes that mean "go to the Location header". GIVEN.
var redirectStatuses = map[int]bool{301: true, 302: true, 303: true, 307: true, 308: true}

// Check requests m.URL and returns a Result. It never returns an error: every
// problem becomes a failed Result with an ErrorType and ErrorMessage.
//
// Rules (the same as check_http_monitor in monitoring/services/checker.py):
//
//  1. Start a Result with a NewCheckID(), the monitor's ID, CheckedAt = the start
//     time in UTC, and FinalURL = m.URL.
//  2. The whole check, redirects and body included, must finish within
//     m.Timeout(): derive ctx with context.WithTimeout (and defer cancel()).
//  3. Follow redirects yourself, so you can validate every hop and count them:
//     copy the client (c := *client) and set
//     c.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
//     Then loop: validateURL, build a GET with http.NewRequestWithContext, set the
//     User-Agent header to opts.UserAgent, c.Do(req). Set FinalURL to the URL you
//     are requesting each time.
//  4. A request error -> Classify(err, m.Timeout()) -> failed Result with no status.
//  5. Record the time the headers arrived (that is ResponseTimeMS) and, if
//     resp.TLS != nil, the earliest PeerCertificates[0].NotAfter seen so far and
//     that hop's hostname.
//  6. A redirect is a 301/302/303/307/308 with a Location header and
//     m.FollowRedirects. More than opts.MaxRedirects of them fails with
//     HTTP_ERROR "Too many redirects (more than 10)" and that status. Resolve
//     relative locations with resp.Request.URL.Parse(location).
//  7. The final status must be within [m.ExpectedStatusMin, m.ExpectedStatusMax],
//     else HTTP_ERROR "HTTP 502 Bad Gateway" (http.StatusText; just "HTTP 599"
//     when there is no text).
//  8. Only when content.HasChecks(m) and the status is OK, read at most
//     opts.ContentMaxBytes+1 bytes (io.LimitReader) so you know whether the body was
//     longer (truncated), keep the first ContentMaxBytes and run content.Evaluate.
//     A failure is CONTENT_ERROR with Evaluate's message, keeping the status code.
//     Without content checks never read the body: just close it.
//  9. Success: Success = true, StatusCode, ResponseTimeMS, and the TLS fields.
//     Failures never carry TLS fields.
//
// Every failure has ResponseTimeMS (time until the failure); StatusCode is set only
// when a response arrived. api.IntPtr helps with the *int fields.
func Check(ctx context.Context, client *http.Client, m api.Monitor, opts Options) api.Result {
	// TODO(milestone 4)
	return api.Result{}
}

// validateURL applies the same URL rules as the server and returns the parsed URL,
// or a message when it is not allowed (check in this order):
//
//	url.Parse fails            -> "Malformed URL"
//	scheme not http or https   -> "Only HTTP and HTTPS URLs are allowed"
//	no hostname (u.Hostname()) -> "URL must include a hostname"
//	u.User != nil              -> "Credentials in monitor URLs are not allowed"
func validateURL(raw string) (*url.URL, string) {
	// TODO(milestone 4)
	return nil, "validateURL is not implemented yet"
}
