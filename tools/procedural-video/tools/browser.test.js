const test = require('node:test');
const assert = require('node:assert/strict');
const { isAllowedRequest, formatBlockedTarget } = require('./browser');

test('isAllowedRequest allows local schemes and registered local server origin', () => {
  const allowed = new Set(['http://127.0.0.1:41234', 'http://localhost:41235']);

  assert.equal(isAllowedRequest('file:///tmp/frame.png', allowed), true);
  assert.equal(isAllowedRequest('data:image/png;base64,AAAA', allowed), true);
  assert.equal(isAllowedRequest('blob:http://127.0.0.1:41234/abc-123', allowed), true);
  assert.equal(isAllowedRequest('http://127.0.0.1:41234/scene/index.html', allowed), true);
  assert.equal(isAllowedRequest('http://localhost:41235/scene/styleboard.html', allowed), true);
});

test('isAllowedRequest blocks remote hosts and unregistered local ports', () => {
  const allowed = ['http://127.0.0.1:41234'];

  assert.equal(isAllowedRequest('https://example.com/', allowed), false);
  assert.equal(isAllowedRequest('http://other-host/', allowed), false);
  assert.equal(isAllowedRequest('http://127.0.0.1:49999/', allowed), false);
  assert.equal(isAllowedRequest('http://localhost:41234/', allowed), false);
  assert.equal(isAllowedRequest('ws://127.0.0.1:41234/', allowed), false);
  assert.equal(isAllowedRequest('not-a-valid-url', allowed), false);
  // Non-local entries in allowedOrigins are ignored.
  assert.equal(isAllowedRequest('https://example.com/x', ['https://example.com']), false);
});

test('formatBlockedTarget logs scheme and host only', () => {
  assert.equal(formatBlockedTarget('https://example.com/secret/path?k=v'), 'https://example.com');
  assert.equal(formatBlockedTarget('http://127.0.0.1:9999/private'), 'http://127.0.0.1:9999');
  assert.equal(formatBlockedTarget('not-a-url'), 'invalid-url');
});
