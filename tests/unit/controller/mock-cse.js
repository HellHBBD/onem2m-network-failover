'use strict';
// Small HTTP mock of the OM2M behaviour the Controller relies on (A's om2m/README.md).
// It reads only the first TCP chunk's body, like OM2M 1.4.1, so split writes fail with 400.
const net = require('net');

const BASE = '/~/in-cse/in-name';

async function startMockCse() {
  const cse = { cins: {}, requests: [], cniOffset: 0, fail: null, n: 0, delayMs: 0 };
  const server = net.createServer((socket) => {
    socket.on('error', () => {});
    socket.once('data', (chunk) => {
      const [head, body = ''] = chunk.toString('latin1').split('\r\n\r\n');
      const [first, ...lines] = head.split('\r\n');
      const [method, target] = first.split(' ');
      const headers = Object.fromEntries(lines.map((l) => [l.slice(0, l.indexOf(':')).toLowerCase(), l.slice(l.indexOf(':') + 1).trim()]));
      cse.requests.push({ method, target, headers, body });
      const reply = (status, rsc, doc) => setTimeout(() => {
        const data = doc ? JSON.stringify(doc) : '';
        socket.end(`HTTP/1.1 ${status} X\r\nX-M2M-RSC: ${rsc}\r\nX-M2M-RI: ${headers['x-m2m-ri']}\r\n` +
          `Content-Length: ${Buffer.byteLength(data)}\r\nConnection: close\r\n\r\n${data}`);
      }, cse.delayMs);
      if (cse.fail) { reply(...cse.fail); return; }
      const [path, query] = target.slice(BASE.length + 1).split('?');
      const latest = path.endsWith('/la');
      const list = cse.cins[latest ? path.slice(0, -3) : path];
      if (!list) { reply(404, 4004); return; }
      if (method === 'POST') {
        if (Number(headers['content-length']) !== body.length) { reply(400, 4000); return; }
        const { con } = JSON.parse(body)['m2m:cin'];
        reply(201, 2001, { 'm2m:cin': cse.add(path, con) });
      } else if (latest) {
        if (list.length) reply(200, 2000, { 'm2m:cin': list[list.length - 1] });
        else reply(404, 4004);
      } else {
        const cnt = { rn: path, cni: list.length + cse.cniOffset };
        if (query === 'rcn=4' && list.length) cnt['m2m:cin'] = list.length === 1 ? list[0] : list;
        reply(200, 2000, { 'm2m:cnt': cnt });
      }
    });
  });
  cse.add = (path, con, ct) => {
    cse.n += 1;
    const stamp = new Date().toISOString().replace(/[-:Z]/g, '').replace('.', ',');
    const cin = { ri: `/in-cse/cin-${cse.n}`, rn: `cin_${cse.n}`, ct: ct || stamp, con };
    (cse.cins[path] = cse.cins[path] || []).push(cin);
    return cin;
  };
  for (const c of ['telemetry', 'commands', 'acknowledgements', 'state']) cse.cins[`Network_Device/${c}`] = [];
  for (const c of ['alarms', 'audit']) cse.cins[`Network_Controller/${c}`] = [];
  await new Promise((r) => { server.listen(0, '127.0.0.1', r); });
  cse.port = server.address().port;
  cse.url = `http://127.0.0.1:${cse.port}${BASE}`;
  cse.close = () => new Promise((r) => { server.close(r); });
  return cse;
}

module.exports = { startMockCse };
