package check

// NewCheckID returns a random version 4 UUID such as
// "6f1c2d4e-8a1b-4c3d-9e5f-1a2b3c4d5e6f". The server uses it to ignore a result it
// has already stored, so resending a batch after a network error is safe.
//
// Fill 16 bytes from crypto/rand.Read, then set the version and variant bits:
//
//	b[6] = (b[6] & 0x0f) | 0x40 // version 4
//	b[8] = (b[8] & 0x3f) | 0x80 // RFC 4122 variant
//
// and format the bytes as hex in groups of 4-2-2-2-6 bytes with dashes
// (fmt.Sprintf's %x works on byte slices: fmt.Sprintf("%x", b[0:4])).
func NewCheckID() string {
	// TODO(milestone 4)
	return ""
}
