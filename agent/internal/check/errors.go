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
//	*net.DNSError                                -> DNS_ERROR    "Host could not be resolved"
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
	case errors.Is(err, context.DeadlineExceeded), errors.As(err, &netErr) && netErr.Timeout():
		return Timeout, fmt.Sprintf("Request exceeded %d seconds", int(timeout.Seconds()))
	case errors.As(err, &dnsErr):
		return DNSError, "Host could not be resolved"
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
