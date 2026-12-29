package main

import (
	"encoding/binary"
	"math/big"
	"math/bits"
	"slices"
	"strings"
)

// Public-input sr25519 verification for a prefix-42 account.
var field = new(big.Int).Sub(new(big.Int).Lsh(big.NewInt(1), 255), big.NewInt(19))
var orderL, _ = new(big.Int).SetString("7237005577332262213973186563042994240857116359379907606001950938285454250989", 10)
var curveD = mul(big.NewInt(-121665), new(big.Int).ModInverse(big.NewInt(121666), field))
var one = big.NewInt(1)

func little(b []byte) *big.Int {
	tmp := slices.Clone(b)
	slices.Reverse(tmp)
	return new(big.Int).SetBytes(tmp)
}

func mul(x, y *big.Int) *big.Int { z := new(big.Int).Mul(x, y); return z.Mod(z, field) }
func add(x, y *big.Int) *big.Int { z := new(big.Int).Add(x, y); return z.Mod(z, field) }
func sub(x, y *big.Int) *big.Int { z := new(big.Int).Sub(x, y); return z.Mod(z, field) }

type point struct{ x, y, z, t *big.Int }

func decodePoint(b []byte) (point, bool) {
	s := little(b)
	if s.Cmp(field) >= 0 || s.Bit(0) != 0 {
		return point{}, false
	}
	ss := mul(s, s)
	u, v := sub(one, ss), add(one, ss)
	vv := mul(v, v)
	w := sub(mul(new(big.Int).Neg(curveD), mul(u, u)), vv)
	root := new(big.Int).ModSqrt(mul(w, vv), field)
	if root == nil || root.Sign() == 0 {
		return point{}, false
	}
	inv := root.ModInverse(root, field)
	dx := mul(inv, v)
	dy := mul(mul(inv, dx), w)
	x, y := mul(add(s, s), dx), mul(u, dy)
	if x.Bit(0) != 0 {
		x.Sub(field, x)
	}
	t := mul(x, y)
	return point{x, y, one, t}, t.Bit(0) == 0 && y.Sign() != 0
}

func (p point) plus(q point) point {
	a := mul(sub(p.y, p.x), sub(q.y, q.x))
	b := mul(add(p.y, p.x), add(q.y, q.x))
	c := mul(mul(p.t, q.t), add(curveD, curveD))
	d := mul(add(p.z, p.z), q.z)
	e, f, g, h := sub(b, a), sub(d, c), add(d, c), add(b, a)
	return point{mul(e, f), mul(g, h), mul(f, g), mul(e, h)}
}

func (p point) times(k *big.Int) point {
	z := point{new(big.Int), one, one, new(big.Int)}
	for i := k.BitLen() - 1; i >= 0; i-- {
		z = z.plus(z)
		if k.Bit(i) != 0 {
			z = z.plus(p)
		}
	}
	return z
}

func (p point) equal(q point) bool {
	return mul(p.x, q.y).Cmp(mul(p.y, q.x)) == 0 || mul(p.x, q.x).Cmp(mul(p.y, q.y)) == 0
}

func keccak(state *[200]byte) {
	var a [25]uint64
	for i := range a {
		a[i] = binary.LittleEndian.Uint64(state[8*i:])
	}
	rc := byte(1)
	for range 24 {
		var c [5]uint64
		for i, x := range a {
			c[i%5] ^= x
		}
		for i := range a {
			a[i] ^= c[(i+4)%5] ^ bits.RotateLeft64(c[(i+1)%5], 1)
		}
		x, y, v := 1, 0, a[1]
		for i := range 24 {
			x, y = y, (2*x+3*y)%5
			a[x+5*y], v = bits.RotateLeft64(v, (i+1)*(i+2)/2), a[x+5*y]
		}
		for i := 0; i < 25; i += 5 {
			row := [5]uint64(a[i : i+5])
			for j := range 5 {
				a[i+j] = row[j] ^ (^row[(j+1)%5] & row[(j+2)%5])
			}
		}
		for j := range 7 {
			if rc&1 != 0 {
				a[0] ^= uint64(1) << ((1 << j) - 1)
			}
			if rc&128 != 0 {
				rc = (rc << 1) ^ 0x71
			} else {
				rc <<= 1
			}
		}
	}
	for i, v := range a {
		binary.LittleEndian.PutUint64(state[i*8:], v)
	}
}

// Merlin uses STROBE-128 with framed metadata and a 64-byte challenge.
type transcript struct {
	state      [200]byte
	pos, begin int
}

func (m *transcript) permute() {
	m.state[m.pos] ^= byte(m.begin)
	m.state[m.pos+1] ^= 4
	m.state[167] ^= 128
	keccak(&m.state)
	m.pos = 0
	m.begin = 0
}

func (m *transcript) absorb(data []byte) {
	for _, v := range data {
		m.state[m.pos] ^= v
		m.pos++
		if m.pos == 166 {
			m.permute()
		}
	}
}

func (m *transcript) op(flags byte, data []byte) {
	old := m.begin
	m.begin = m.pos + 1
	m.absorb([]byte{byte(old), flags})
	if flags&4 != 0 && m.pos != 0 {
		m.permute()
	}
	m.absorb(data)
}

func (m *transcript) message(label string, data []byte) {
	m.op(18, binary.LittleEndian.AppendUint32([]byte(label), uint32(len(data))))
	m.op(2, data)
}

func challenge(pub, r, msg []byte) *big.Int {
	var m transcript
	copy(m.state[:], "\x01\xa8\x01\x00\x01\x60STROBEv1.0.2")
	keccak(&m.state)
	m.op(18, []byte("Merlin v1.0"))
	m.message("dom-sep", []byte("SigningContext"))
	m.message("", []byte("substrate"))
	m.message("sign-bytes", msg)
	m.message("proto-name", []byte("Schnorr-sig"))
	m.message("sign:pk", pub)
	m.message("sign:R", r)
	m.op(18, binary.LittleEndian.AppendUint32([]byte("sign:c"), 64))
	m.op(7, nil)
	k := little(m.state[:64])
	return k.Mod(k, orderL)
}

func verifySignature(key, text, signature string) bool {
	const alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
	addr := new(big.Int)
	for _, r := range key {
		i := strings.IndexRune(alphabet, r)
		if i < 0 {
			return false
		}
		addr.Mul(addr, big.NewInt(58)).Add(addr, big.NewInt(int64(i)))
	}
	raw := addr.Bytes()
	if len(raw) != 35 || raw[0] != 42 {
		return false
	}
	pub := raw[1:33]
	sig := unhex(signature)
	if len(sig) != 64 || sig[63]&128 == 0 {
		return false
	}
	sig[63] &= 127
	z := little(sig[32:])
	if z.Cmp(orderL) >= 0 {
		return false
	}
	pk, ok := decodePoint(pub)
	if !ok {
		return false
	}
	r, ok := decodePoint(sig[:32])
	if !ok {
		return false
	}
	generator, ok := decodePoint(unhex("e2f2ae0a6abc4e71a884a961c500515f58e30b6aa582dd8db6a65945e08d2d76"))
	valid(ok)
	lhs := generator.times(z)
	for _, msg := range []string{text, "<Bytes>" + text + "</Bytes>"} {
		if lhs.equal(r.plus(pk.times(challenge(pub, sig[:32], []byte(msg))))) {
			return true
		}
	}
	return false
}
