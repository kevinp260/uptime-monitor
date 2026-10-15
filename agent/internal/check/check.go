// Package check performs one HTTP check of one monitor, like the built-in Python checker.
package check

import (
	"context"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
	"github.com/kevinp260/uptime-monitor/agent/internal/content"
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

var redirectStatuses = map[int]bool{301: true, 302: true, 303: true, 307: true, 308: true}

// Check requests m.URL and returns a Result. It never returns an error: every
// problem becomes a failed Result with an ErrorType and ErrorMessage.
//
// Rules (the same as monitoring/services/checker.py):
//   - The whole check, including redirects and reading the body, must finish
//     within m.TimeoutSeconds.
//   - Redirects are followed by hand, at most opts.MaxRedirects of them, and only
//     when m.FollowRedirects is true. Copy client and set CheckRedirect to return
//     http.ErrUseLastResponse so the client itself never follows them.
//   - Success means the final status is within [ExpectedStatusMin, ExpectedStatusMax]
//     and, if the monitor has content checks, content.Evaluate passes on at most
//     opts.ContentMaxBytes of the body. Without content checks, never read the body.
//   - ResponseTimeMS is the time until the final response's headers arrived.
//   - TLSExpiresAt is the soonest certificate expiry seen on any HTTPS hop, and
//     TLSHost that hop's hostname. Both are reported on success only.
//   - A DNS lookup that got no answer is tried once more after DNSRetryDelay, if the
//     timeout leaves room; a name that does not exist is not retried.
func Check(ctx context.Context, client *http.Client, m api.Monitor, opts Options) api.Result {
	ctx, cancel := context.WithTimeout(ctx, m.Timeout())
	defer cancel()
	result := checkOnce(ctx, client, m, opts)
	if result.ErrorType == DNSError && result.ErrorMessage == DNSNoAnswerMessage {
		if deadline, ok := ctx.Deadline(); ok && time.Until(deadline) > DNSRetryDelay+time.Second {
			select {
			case <-time.After(DNSRetryDelay):
				result = checkOnce(ctx, client, m, opts)
			case <-ctx.Done():
			}
		}
	}
	return result
}

// DNSRetryDelay is the pause before retrying a DNS lookup that got no answer.
var DNSRetryDelay = time.Second

// checkOnce is one attempt; ctx already carries the monitor's time limit.
func checkOnce(ctx context.Context, client *http.Client, m api.Monitor, opts Options) api.Result {
	start := time.Now()
	result := api.Result{CheckID: NewCheckID(), MonitorID: m.ID, CheckedAt: start.UTC(), FinalURL: m.URL}
	fail := func(errorType, message string, statusCode *int) api.Result {
		elapsed := int(time.Since(start).Milliseconds())
		result.ErrorType, result.ErrorMessage = errorType, message
		result.StatusCode, result.ResponseTimeMS = statusCode, &elapsed
		return result
	}

	c := *client
	c.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }

	var tlsExpires *time.Time
	tlsHost := ""
	current := m.URL
	for hop := 0; ; hop++ {
		target, message := validateURL(current)
		if message != "" {
			result.FinalURL = current
			return fail(InvalidURL, message, nil)
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, target.String(), nil)
		if err != nil {
			return fail(InvalidURL, "Invalid URL: "+err.Error(), nil)
		}
		req.Header.Set("User-Agent", opts.UserAgent)
		result.FinalURL = target.String()

		resp, err := c.Do(req)
		if err != nil {
			errorType, message := Classify(err, m.Timeout())
			return fail(errorType, message, nil)
		}
		headersAt := time.Since(start)
		status := resp.StatusCode
		if resp.TLS != nil && len(resp.TLS.PeerCertificates) > 0 {
			notAfter := resp.TLS.PeerCertificates[0].NotAfter.UTC()
			if tlsExpires == nil || notAfter.Before(*tlsExpires) {
				tlsExpires, tlsHost = &notAfter, target.Hostname()
			}
		}
		location := resp.Header.Get("Location")
		isRedirect := m.FollowRedirects && redirectStatuses[status] && location != ""
		statusOK := status >= m.ExpectedStatusMin && status <= m.ExpectedStatusMax

		var verdict *content.Outcome
		if content.HasChecks(m) && statusOK && !isRedirect {
			body, readErr := io.ReadAll(io.LimitReader(resp.Body, int64(opts.ContentMaxBytes)+1))
			if readErr != nil {
				resp.Body.Close()
				errorType, message := Classify(readErr, m.Timeout())
				return fail(errorType, message, &status)
			}
			truncated := len(body) > opts.ContentMaxBytes
			if truncated {
				body = body[:opts.ContentMaxBytes]
			}
			outcome := content.Evaluate(m, body, truncated, opts.ContentMaxBytes)
			verdict = &outcome
		}
		resp.Body.Close()

		if isRedirect {
			if hop >= opts.MaxRedirects {
				return fail(HTTPError, "Too many redirects (more than "+strconv.Itoa(opts.MaxRedirects)+")", &status)
			}
			next, err := resp.Request.URL.Parse(location)
			if err != nil {
				return fail(InvalidURL, "Invalid URL: "+err.Error(), &status)
			}
			current = next.String()
			continue
		}

		elapsed := int(headersAt.Milliseconds())
		result.StatusCode, result.ResponseTimeMS = &status, &elapsed
		switch {
		case !statusOK:
			detail := "HTTP " + strconv.Itoa(status)
			if text := http.StatusText(status); text != "" {
				detail += " " + text
			}
			result.ErrorType, result.ErrorMessage = HTTPError, detail
		case verdict != nil && !verdict.OK:
			result.ErrorType, result.ErrorMessage = ContentError, verdict.Message
		default:
			result.Success = true
			result.TLSExpiresAt, result.TLSHost = tlsExpires, tlsHost
		}
		return result
	}
}

// validateURL applies the same URL rules as the server: http(s) only, a hostname,
// and no user:password@ part. It returns a message when the URL is not allowed.
func validateURL(raw string) (*url.URL, string) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, "Malformed URL"
	}
	if u.Scheme != "http" && u.Scheme != "https" {
		return nil, "Only HTTP and HTTPS URLs are allowed"
	}
	if u.Hostname() == "" {
		return nil, "URL must include a hostname"
	}
	if u.User != nil {
		return nil, "Credentials in monitor URLs are not allowed"
	}
	return u, ""
}
