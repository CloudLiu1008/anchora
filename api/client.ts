// Node 24 runs this TypeScript directly. The client uses built-ins only.
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'

type Block = { block_id: string; text: string; locator: { sheet: string; address: string } }
type Version = { version_id: string; parent_version_id: string | null; parse_id: string; status: string; blocks: Block[] }
type Citation = { citation_id: string; version_id: string; quote: string }
type Check = { status: string; reason: string | null }
type State = { first: Version; second: Version; a: Citation; b: Citation }

const [phase, port] = process.argv.slice(2)
assert.match(port, /^[0-9]{1,5}$/)
const base = 'http://127.0.0.1:' + port + '/v1'
const token = process.env.DEMO_A!
const other = process.env.DEMO_B!
assert(token && other && token !== other)
const ms: Record<string, number> = {}

async function request<T>(label: string, route: string, init: RequestInit, expected=200, identity=token): Promise<T> {
  const start = performance.now()
  const headers = new Headers(init.headers)
  headers.set('Authorization','Bearer ' + identity)
  const res = await fetch(base + route, { ...init, headers, redirect: 'error', signal: AbortSignal.timeout(25000) })
  const body = await res.json() as T
  ms[label] = Math.round((performance.now() - start) * 10) / 10
  assert.equal(res.status, expected, label)
  assert.equal(res.headers.get('cache-control'), 'no-store')
  return body
}

function upload(label: string, name: string, key: string, parent?: string, expected=200) {
  const headers = new Headers({
    'Idempotency-Key':key,
    'Content-Type':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
  })
  if (parent) headers.set('Parent-Version-Id',parent)
  return request<Version>(label,'/versions',{method:'POST',headers,body:readFileSync(name)},expected)
}

function cite(label: string, v: Version, key: string) {
  const hits = v.blocks.filter(b => b.locator.sheet === '配置' && b.locator.address === 'C2')
  assert.equal(hits.length,1)
  const [b] = hits
  const body = JSON.stringify({parse_id:v.parse_id, block_id:b.block_id, start:0, end:Array.from(b.text).length})
  return request<Citation>(label,'/versions/' + v.version_id + '/citations',{
    method:'POST', headers:{'Idempotency-Key':key,'Content-Type':'application/json'}, body
  })
}

function check(label:string, e:Citation, v?:Version, status=200, identity=token) {
  const suffix = v ? '?version_id=' + v.version_id : ''
  return request<Check>(label,'/citations/' + e.citation_id + '/verification' + suffix,{},status,identity)
}

const matched = {status:'matched',reason:null}
const mismatch = {status:'mismatch',reason:'VERSION_MISMATCH'}
if (phase === 'create') {
  const first = await upload('import1','x1.xlsx','v1')
  const second = await upload('import2','x2.xlsx','v2',first.version_id)
  assert.equal(second.parent_version_id,first.version_id)
  assert.equal(first.status,'complete')
  assert.equal(second.status,'complete')
  assert.deepEqual(await upload('retry','x1.xlsx','v1'),first)
  await upload('conflict','x2.xlsx','v1',undefined,409)
  const a = await cite('cite1',first,'cell1')
  const b = await cite('cite2',second,'cell2')
  assert.equal(a.quote,'16 GB')
  assert.equal(b.quote,'32 GB')
  assert.deepEqual(await cite('retryCitation',first,'cell1'),a)
  assert.deepEqual(await check('verify',a),matched)
  assert.deepEqual(await check('wrongVersion',a,second),mismatch)
  await check('otherScope',a,undefined,404,other)
  writeFileSync('ids.json',JSON.stringify({first,second,a,b}),{flag:'wx'})
} else {
  const {first,second,a,b} = JSON.parse(readFileSync('ids.json','utf8')) as State
  if (phase === 'restart') {
    assert.deepEqual(await check('verify1',a),matched)
    assert.deepEqual(await check('verify2',b),matched)
    assert.deepEqual(await check('wrongVersion',b,first),mismatch)
    assert.deepEqual(await upload('retryAfterRestart','x2.xlsx','v2',first.version_id),second)
    await check('otherScope',b,undefined,404,other)
  } else {
    assert.equal(phase,'missing')
    assert.deepEqual(await check('noSource',a),{status:'unavailable',reason:'SOURCE_UNAVAILABLE'})
    assert.deepEqual(await check('intact',b),matched)
  }
}
console.log(JSON.stringify({phase,ms}))
