package check

import (
	"context"
	"net"
	"net/http"
	"testing"
)

// Tests for NewHTTPClient and IsBlockedIP: checks must not reach private addresses
// unless the server allows it.

func TestPrivateTargetsBlockedByDefault(t *testing.T) {
	server := serve(t, func(w http.ResponseWriter, r *http.Request) { t.Error("request must not reach a private address") })
	opts := testOpts
	opts.AllowPrivate = false
	r := Check(context.Background(), NewHTTPClient(opts), monitor(server.URL), opts)
	wantFailure(t, r, InvalidURL, "Hostname resolves to a private, local, or reserved address")
}

func TestIsBlockedIP(t *testing.T) {
	blocked := []string{
		"127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0", "255.255.255.255",
		"::1", "fd00::1", "fe80::1", "224.0.0.1", "::ffff:10.0.0.1",
		// Not covered by net.IP's methods; found in code review:
		"100.100.100.200", "100.64.0.1", "100.127.255.254", "198.18.0.1", "192.0.2.1", "203.0.113.9", "2001:db8::1",
	}
	allowed := []string{"93.184.216.34", "1.1.1.1", "8.8.8.8", "100.63.255.255", "100.128.0.1", "2606:4700:4700::1111"}
	for _, s := range blocked {
		if !IsBlockedIP(net.ParseIP(s)) {
			t.Errorf("%s should be blocked", s)
		}
	}
	for _, s := range allowed {
		if IsBlockedIP(net.ParseIP(s)) {
			t.Errorf("%s should be allowed", s)
		}
	}
}

func TestNoShorterPhaseTimeouts(t *testing.T) {
	// The monitor's own timeout (via the request context) must be the only limit;
	// a 10 s TLS handshake cap would fail 15-60 s monitors early.
	transport := NewHTTPClient(Options{}).Transport.(*http.Transport)
	if transport.TLSHandshakeTimeout != 0 || transport.ResponseHeaderTimeout != 0 {
		t.Errorf("TLSHandshakeTimeout=%v ResponseHeaderTimeout=%v, want 0 (rely on the check's deadline)",
			transport.TLSHandshakeTimeout, transport.ResponseHeaderTimeout)
	}
	if !transport.DisableKeepAlives || transport.Proxy != nil {
		t.Errorf("checks must use a fresh, direct connection")
	}
}
