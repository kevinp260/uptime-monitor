package check

import (
	"crypto/rand"
	"fmt"
)

// NewCheckID returns a random (version 4) UUID such as
// "6f1c2d4e-8a1b-4c3d-9e5f-1a2b3c4d5e6f". The server uses it to ignore a result it
// has already stored, so resending a batch after a network error is safe.
func NewCheckID() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic(err) // crypto/rand never fails on supported platforms
	}
	b[6] = (b[6] & 0x0f) | 0x40 // version 4
	b[8] = (b[8] & 0x3f) | 0x80 // RFC 4122 variant
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}
