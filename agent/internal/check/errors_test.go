package check

import (
	"context"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"syscall"
	"testing"
	"time"
)

func TestErrorTypesMatchServer(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "testdata", "contract", "error_types.json"))
	if err != nil {
		t.Fatal(err)
	}
	var fromServer []string
	if err := json.Unmarshal(data, &fromServer); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(ErrorTypes, fromServer) {
		t.Errorf("ErrorTypes = %v\nserver has  %v", ErrorTypes, fromServer)
	}
}

func TestClassify(t *testing.T) {
	refused := &net.OpError{Op: "dial", Net: "tcp", Err: os.NewSyscallError("connect", syscall.ECONNREFUSED)}
	tests := []struct {
		name     string
		err      error
		wantType string
		wantMsg  string
	}{
		{"private", fmt.Errorf("dial: %w", ErrPrivateTarget), InvalidURL, "Hostname resolves to a private, local, or reserved address"},
		{"deadline", fmt.Errorf("get: %w", context.DeadlineExceeded), Timeout, "Request exceeded 10 seconds"},
		{"dns not found", &net.DNSError{Err: "no such host", Name: "nope.invalid", IsNotFound: true}, DNSError, DNSNotFoundMessage},
		{"dns server failure", &net.DNSError{Err: "server misbehaving", Name: "example.com", IsTemporary: true}, DNSError, DNSNoAnswerMessage},
		{"dns server timeout", &net.DNSError{Err: "i/o timeout", Name: "example.com", IsTimeout: true}, DNSError, DNSNoAnswerMessage},
		{"dns cut off by the check deadline", &net.DNSError{Err: "i/o timeout", Name: "example.com", IsTimeout: true, UnwrapErr: context.DeadlineExceeded}, Timeout, "Request exceeded 10 seconds"},
		{"unknown CA", fmt.Errorf("get: %w", x509.UnknownAuthorityError{}), TLSError, "TLS certificate or handshake validation failed"},
		{"hostname", x509.HostnameError{Host: "x"}, TLSError, "TLS certificate or handshake validation failed"},
		{"refused", refused, ConnectionError, "Connection failed"},
		{"other", errors.New("something odd"), UnknownError, "HTTP client error: something odd"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			gotType, gotMsg := Classify(tt.err, 10*time.Second)
			if gotType != tt.wantType || gotMsg != tt.wantMsg {
				t.Errorf("Classify() = %s %q, want %s %q", gotType, gotMsg, tt.wantType, tt.wantMsg)
			}
		})
	}
}
