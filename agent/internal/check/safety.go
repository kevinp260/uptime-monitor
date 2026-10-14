package check

import (
	"net"
	"net/http"
	"syscall"
	"time"
)

// NewHTTPClient returns the *http.Client used for checks.
//
//   - A fresh connection per request (keep-alives off), so every response time
//     includes DNS, TCP and TLS like the built-in checker's.
//   - Unless opts.AllowPrivate is set, the dialer refuses to connect to private,
//     loopback, link-local, multicast or unspecified addresses (ErrPrivateTarget).
//     The check runs on the resolved IP right before connecting, so a hostname that
//     resolves to 10.0.0.5 is blocked too.
//
// Timeouts and redirects are handled by Check, not here.
func NewHTTPClient(opts Options) *http.Client {
	dialer := &net.Dialer{Timeout: 30 * time.Second}
	if !opts.AllowPrivate {
		dialer.Control = func(network, address string, _ syscall.RawConn) error {
			host, _, err := net.SplitHostPort(address)
			if err != nil {
				return err
			}
			if ip := net.ParseIP(host); ip == nil || IsBlockedIP(ip) {
				return ErrPrivateTarget
			}
			return nil
		}
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.DialContext = dialer.DialContext
	transport.DisableKeepAlives = true
	transport.Proxy = nil // checks go straight to the site
	return &http.Client{Transport: transport}
}

// IsBlockedIP reports whether ip is an address checks must not reach by default.
func IsBlockedIP(ip net.IP) bool {
	if ip.IsPrivate() || ip.IsLoopback() || ip.IsLinkLocalUnicast() || ip.IsLinkLocalMulticast() ||
		ip.IsInterfaceLocalMulticast() || ip.IsMulticast() || ip.IsUnspecified() {
		return true
	}
	if v4 := ip.To4(); v4 != nil {
		return v4[0] == 0 || v4[0] >= 240 // 0.0.0.0/8 and 240.0.0.0/4 (reserved, broadcast)
	}
	return false
}
