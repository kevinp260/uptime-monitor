package check

import (
	"context"
	"net"
	"net/http"
	"testing"
)

// MILESTONE 8 (stretch). These tests are skipped until you remove the t.Skip lines.

func TestPrivateTargetsBlockedByDefault(t *testing.T) {
	t.Skip("milestone 8 (stretch): delete this line when you start it")
	server := serve(t, func(w http.ResponseWriter, r *http.Request) { t.Error("request must not reach a private address") })
	opts := testOpts
	opts.AllowPrivate = false
	r := Check(context.Background(), NewHTTPClient(opts), monitor(server.URL), opts)
	wantFailure(t, r, InvalidURL, "Hostname resolves to a private, local, or reserved address")
}

func TestIsBlockedIP(t *testing.T) {
	t.Skip("milestone 8 (stretch): delete this line when you start it")
	blocked := []string{"127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0", "255.255.255.255", "::1", "fd00::1", "fe80::1", "224.0.0.1"}
	allowed := []string{"93.184.216.34", "1.1.1.1", "2606:4700:4700::1111"}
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
