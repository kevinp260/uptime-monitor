package check

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"io"
	"net"
	"strings"
	"syscall"
	"time"
)

// Error types, identical to CheckResult.ErrorType on the Django side. GIVEN.
// errors_test.go checks this list against testdata/contract/error_types.json.
const (
	ConnectionError = "CONNECTION_ERROR"
	ContentError    = "CONTENT_ERROR"
	DNSError        = "DNS_ERROR"
	HTTPError       = "HTTP_ERROR"
	InvalidURL      = "INVALID_URL"
	Timeout         = "TIMEOUT"
	TLSError        = "TLS_ERROR"
	UnknownError    = "UNKNOWN_ERROR"
)

// DNS failure messages, the same as the built-in checker's. "Name not found" means the
// domain has no such record; "no answer" means the DNS server failed or timed out, which
// is usually a problem on the checking side and is retried once (see Check).
const (
	DNSNotFoundMessage = "Host could not be resolved: name not found"
	DNSNoAnswerMessage = "Host could not be resolved: no answer from the DNS server"
)

// ErrorTypes lists every error type, sorted.
var ErrorTypes = []string{ConnectionError, ContentError, DNSError, HTTPError, InvalidURL, Timeout, TLSError, UnknownError}

// ErrPrivateTarget is returned by the dialer from NewHTTPClient when a monitor's
// host resolves to a private, loopback or otherwise reserved address.
var ErrPrivateTarget = errors.New("Hostname resolves to a private, local, or reserved address")

// Classify turns a request error into an error type and a short, human message.
// The messages match the built-in Python checker word for word.
//
//	errors.Is(err, ErrPrivateTarget)             -> INVALID_URL  "Hostname resolves to a private, local, or reserved address"
//	deadline exceeded / net.Error with Timeout() -> TIMEOUT      "Request exceeded 10 seconds"
//	*net.DNSError, name not found                -> DNS_ERROR    "Host could not be resolved: name not found"
//	*net.DNSError, anything else                 -> DNS_ERROR    "Host could not be resolved: no answer from the DNS server"
//	certificate / TLS handshake problems         -> TLS_ERROR    "TLS certificate or handshake validation failed"
//	refused, reset, closed connections           -> CONNECTION_ERROR "Connection failed"
//	anything else                                -> UNKNOWN_ERROR "HTTP client error: <err>"
func Classify(err error, timeout time.Duration) (errorType, message string) {
	var (
		netErr      net.Error
		dnsErr      *net.DNSError
		unknownAuth x509.UnknownAuthorityError
		hostErr     x509.HostnameError
		invalidCert x509.CertificateInvalidError
		verifyErr   *tls.CertificateVerificationError
		recordErr   tls.RecordHeaderError
		alertErr    tls.AlertError
		opErr       *net.OpError
	)
	switch {
	case errors.Is(err, ErrPrivateTarget):
		return InvalidURL, ErrPrivateTarget.Error()
	case errors.Is(err, context.DeadlineExceeded):
		// The check's own time limit ran out (a DNS error caused by it wraps it too).
		return Timeout, fmt.Sprintf("Request exceeded %d seconds", int(timeout.Seconds()))
	case errors.As(err, &dnsErr):
		// Before the generic timeout case: a DNS server that times out is "no answer",
		// not the site being slow.
		if dnsErr.IsNotFound {
			return DNSError, DNSNotFoundMessage
		}
		return DNSError, DNSNoAnswerMessage
	case errors.As(err, &netErr) && netErr.Timeout():
		return Timeout, fmt.Sprintf("Request exceeded %d seconds", int(timeout.Seconds()))
	case errors.As(err, &unknownAuth), errors.As(err, &hostErr), errors.As(err, &invalidCert),
		errors.As(err, &verifyErr), errors.As(err, &recordErr), errors.As(err, &alertErr),
		strings.Contains(err.Error(), "tls: "):
		return TLSError, "TLS certificate or handshake validation failed"
	case errors.Is(err, syscall.ECONNREFUSED), errors.Is(err, syscall.ECONNRESET),
		errors.Is(err, io.EOF), errors.Is(err, io.ErrUnexpectedEOF), errors.As(err, &opErr):
		return ConnectionError, "Connection failed"
	default:
		return UnknownError, "HTTP client error: " + err.Error()
	}
}
