package check

import (
	"net"
	"net/http"
)

// NewHTTPClient returns the *http.Client used for checks.
//
// MILESTONE 8 (stretch). Until then it returns a plain client, which works but
// does not block private addresses (TestPrivateTargetsBlockedByDefault and
// TestIsBlockedIP fail).
//
// The finished version should:
//   - Use a fresh connection per request: clone http.DefaultTransport
//     (http.DefaultTransport.(*http.Transport).Clone()) and set DisableKeepAlives,
//     so every response time includes DNS, TCP and TLS like the built-in checker's.
//     Also set Proxy = nil so checks go straight to the site.
//   - Unless opts.AllowPrivate, refuse to connect to blocked addresses. Give the
//     transport a net.Dialer whose Control function runs right before each connection
//     with the already-resolved "ip:port": split it (net.SplitHostPort), parse the IP,
//     and return ErrPrivateTarget when IsBlockedIP says so. Checking the resolved IP
//     (not the hostname) also stops a hostname that points at 10.0.0.5.
//     transport.DialContext = dialer.DialContext
//
// Timeouts and redirects are handled by Check, not here.
func NewHTTPClient(opts Options) *http.Client {
	// TODO(milestone 8)
	return &http.Client{}
}

// IsBlockedIP reports whether checks must not reach ip by default: private,
// loopback, link-local (unicast and multicast), interface-local multicast,
// multicast, unspecified, and for IPv4 also 0.0.0.0/8 and 240.0.0.0/4 (which
// includes 255.255.255.255). net.IP has a method for almost each of these.
func IsBlockedIP(ip net.IP) bool {
	// TODO(milestone 8)
	return false
}
