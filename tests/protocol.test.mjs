import assert from 'node:assert/strict'
import test from 'node:test'
import { parseResult, safeLog } from '../lib/runner-protocol.js'

test('log omits payload, credentials, raw output and response contents', () => {
  const data = {password:'test-secret', llmApiKey:'test-secret', ttsApiKey:'test-secret',
    nested:{token:'test-secret'}, action:'test-secret', ok:true}
  assert.deepEqual(JSON.parse(safeLog(data, 0, data)), {exitCode:0, dryRun:false, parsed:true, ok:true})
})
test('exam output must end with a matching framed result', () => {
  const body = '{"action":"status","ok":true}'
  const framed = 'log\r\n@@EXAM_RESULT@@\r\n' + body + '\n'
  assert.equal(parseResult(framed, 'status').ok, true)
  for (const invalid of [body, framed + '{', framed + body, '', '@@EXAM_RESULT@@\n{}']) {
    assert.equal(parseResult(invalid, 'status'), null)
  }
  assert.equal(parseResult(framed, 'list'), null)
})
test('reading protocol rejects a truncated final line', () => {
  const body = '{"books":[],"ok":true}'
  assert.equal(parseResult(body).ok, true)
  assert.equal(parseResult(body + '\n{'), null)
  assert.equal(parseResult('{"ok":false}').ok, false)
})
