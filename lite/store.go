package main

import (
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"unicode"
	"unicode/utf8"
)

const passwordIterations = 210000

var (
	errUsernameTaken  = errors.New("username is already in use")
	errAccountChanged = errors.New("account changed; please sign in again")
)

type Account struct {
	ID         int    `json:"id"`
	Username   string `json:"username"`
	Salt       string `json:"salt"`
	Hash       string `json:"password_hash"`
	Iterations int    `json:"iterations"`
	Version    uint64 `json:"password_version"`
	Role       int    `json:"role"`
}

type Store struct {
	mu       sync.RWMutex
	path     string
	maxUsers int
	accounts []Account
}

func newStore(path string, max int) *Store {
	return &Store{path: path, maxUsers: max, accounts: []Account{}}
}

func loadStore(path string, max int) (*Store, error) {
	s := newStore(path, max)
	if err := readJSON(path, &s.accounts); err != nil {
		return nil, err
	}
	if len(s.accounts) < 1 || len(s.accounts) > max {
		return nil, errors.New("invalid account count")
	}
	names, ids := map[string]bool{}, map[int]bool{}
	for _, a := range s.accounts {
		salt, saltErr := base64.RawURLEncoding.DecodeString(a.Salt)
		hash, hashErr := base64.RawURLEncoding.DecodeString(a.Hash)
		if validateUsername(a.Username) != nil || names[a.Username] || ids[a.ID] || a.ID < 1 || a.Version < 1 || a.Iterations < 100000 || a.Iterations > 500000 || saltErr != nil || hashErr != nil || len(salt) != 16 || len(hash) != 32 || (a.Role != 0 && a.Role != 2) {
			return nil, errors.New("invalid account database")
		}
		names[a.Username], ids[a.ID] = true, true
	}
	return s, nil
}

func readJSON(path string, target any) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}
	if info.Size() > 256*1024 {
		return errors.New("configuration or account file is too large")
	}
	decoder := json.NewDecoder(io.LimitReader(f, 256*1024+1))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return err
	}
	if decoder.Decode(new(any)) != io.EOF {
		return errors.New("unexpected trailing JSON data")
	}
	return nil
}

func saveJSON(path string, value any) error {
	encoded, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".openlist-write-*")
	if err != nil {
		return err
	}
	tmpPath := tmp.Name()
	defer os.Remove(tmpPath)
	if err := tmp.Chmod(0600); err != nil {
		_ = tmp.Close()
		return err
	}
	if _, err := tmp.Write(append(encoded, '\n')); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmpPath, path)
}

func validateUsername(name string) error {
	if len(name) < 1 || len(name) > 64 || !utf8.ValidString(name) {
		return errors.New("username must contain 1 to 64 bytes")
	}
	for _, char := range name {
		if !unicode.IsLetter(char) && !unicode.IsDigit(char) && !strings.ContainsRune("._-", char) {
			return errors.New("username may contain letters, numbers, dot, underscore or hyphen")
		}
	}
	return nil
}

func validatePassword(password string) error {
	if utf8.RuneCountInString(password) < 12 || len(password) > 128 || !utf8.ValidString(password) {
		return errors.New("password must contain at least 12 characters and at most 128 bytes")
	}
	return nil
}

// Match the public OpenList login/hash wire format; server-side storage uses PBKDF2.
func staticHash(password string) string {
	hash := sha256.Sum256([]byte(password + "-https://github.com/alist-org/alist"))
	return hex.EncodeToString(hash[:])
}

func newPassword(password string) (salt, hash string, err error) {
	if err = validatePassword(password); err != nil {
		return
	}
	var random [16]byte
	if _, err = rand.Read(random[:]); err != nil {
		return
	}
	key, err := pbkdf2.Key(sha256.New, staticHash(password), random[:], passwordIterations, 32)
	return base64.RawURLEncoding.EncodeToString(random[:]), base64.RawURLEncoding.EncodeToString(key), err
}

func (a Account) verifyStatic(password string) bool {
	decoded, err := hex.DecodeString(password)
	if err != nil || len(decoded) != 32 {
		return false
	}
	salt, err := base64.RawURLEncoding.DecodeString(a.Salt)
	if err != nil {
		return false
	}
	expected, err := base64.RawURLEncoding.DecodeString(a.Hash)
	if err != nil {
		return false
	}
	key, err := pbkdf2.Key(sha256.New, strings.ToLower(password), salt, a.Iterations, 32)
	return err == nil && subtle.ConstantTimeCompare(key, expected) == 1
}

func (s *Store) get(name string) (Account, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	for _, a := range s.accounts {
		if a.Username == name {
			return a, true
		}
	}
	return Account{}, false
}

func (s *Store) add(name, password string, role int) error {
	if err := validateUsername(name); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.accounts) >= s.maxUsers {
		return errors.New("account limit reached")
	}
	for _, a := range s.accounts {
		if a.Username == name {
			return errors.New("account already exists")
		}
	}
	salt, hash, err := newPassword(password)
	if err != nil {
		return err
	}
	updated := append(append([]Account(nil), s.accounts...), Account{
		ID: len(s.accounts) + 1, Username: name, Salt: salt, Hash: hash, Iterations: passwordIterations, Version: 1, Role: role,
	})
	if err := saveJSON(s.path, updated); err != nil {
		return err
	}
	s.accounts = updated
	return nil
}

func (s *Store) changePassword(name, password string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	for i, a := range s.accounts {
		if a.Username != name {
			continue
		}
		salt, hash, err := newPassword(password)
		if err != nil {
			return err
		}
		updated := append([]Account(nil), s.accounts...)
		updated[i].Salt, updated[i].Hash = salt, hash
		updated[i].Iterations = passwordIterations
		updated[i].Version++
		if err := saveJSON(s.path, updated); err != nil {
			return err
		}
		s.accounts = updated
		return nil
	}
	return fmt.Errorf("account %q does not exist", name)
}

// updateAccount 在同一个锁和同一次原子写入中更新用户名及可选密码。
// 账号 ID、角色与其他账号保持不变；写盘失败不会先修改内存中的账号。
// expectedVersion 防止密码验证期间账号已被其他操作修改后仍接受旧的验证结果。
func (s *Store) updateAccount(name string, expectedVersion uint64, newName string, password *string) error {
	if err := validateUsername(newName); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, account := range s.accounts {
		if account.Username == newName && account.Username != name {
			return errUsernameTaken
		}
	}
	for i, account := range s.accounts {
		if account.Username != name {
			continue
		}
		if account.Version != expectedVersion {
			return errAccountChanged
		}
		updated := append([]Account(nil), s.accounts...)
		updated[i].Username = newName
		if password != nil {
			salt, hash, err := newPassword(*password)
			if err != nil {
				return err
			}
			updated[i].Salt, updated[i].Hash = salt, hash
			updated[i].Iterations = passwordIterations
		}
		// 用户名同样属于账号身份；更新版本会使尚未清理的旧会话也立即失效。
		updated[i].Version++
		if err := saveJSON(s.path, updated); err != nil {
			return err
		}
		s.accounts = updated
		return nil
	}
	return errAccountChanged
}
