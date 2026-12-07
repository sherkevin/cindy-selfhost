// The official desktop/mobile SDK and QR codec, using one operator-owned HTTPS origin.
import assert from 'node:assert/strict';
import { createHash, randomBytes, randomUUID } from 'node:crypto';

export async function verifyQrFlow(sdk, desktop, account, apiOrigin, transport) {
  const phone = () => new sdk.CindyAuthClient({ baseUrl: apiOrigin.href.replace(/\/$/, ''), region: 'global',
    clientType: 'mobile', deviceId: randomUUID(), fetch: transport });
  const mobile = phone();
  const secret = randomBytes(32).toString('base64url');
  const proof = createHash('sha256').update(secret).digest('base64url');
  const bearer = account.accessToken;
  const created = await desktop.createQrHandoff(bearer);
  const url = sdk.encodeQrLoginUrl(apiOrigin.origin + '/device-sign-in/', {kind:'handoff', region:created.region,
    id:created.handoffId, scanToken:created.scanToken, deviceName:'Project workstation'});
  const uri = new URL(url);
  assert.equal(uri.origin, apiOrigin.origin);
  const page = await fetch(url, {redirect:'error'});
  assert.equal(page.headers.get('referrer-policy'), 'no-referrer');
  assert.equal(page.headers.get('cache-control'), 'no-store');
  const text = await page.text();
  assert(text.includes('扫码登录') && !text.includes(created.scanToken));
  const decoded = sdk.decodeQrLoginUrl(url);
  assert.equal(decoded.kind, 'handoff');
  const id = decoded.id;
  const claim = {handoffId:id, scanToken:decoded.scanToken, pollSecretHash:proof, deviceName:'Mobile test', platform:'android'};
  assert.equal((await desktop.qrHandoffState(bearer,id)).status,'pending');
  assert.equal((await mobile.claimQrHandoff(claim)).status,'claimed');
  await assert.rejects(phone().claimQrHandoff(claim), e => e.statusCode === 409);
  const state = await desktop.qrHandoffState(bearer,id);
  assert.deepEqual(state.requester,{clientType:'mobile',deviceName:'Mobile test',platform:'android'});
  assert.equal((await mobile.pollQrHandoff(id,secret)).status,'pending');
  await assert.rejects(phone().pollQrHandoff(id,secret), e => e.statusCode === 401);
  await desktop.decideQrHandoff(bearer,id,true);
  const paired = await mobile.pollQrHandoff(id,secret);
  assert.equal(paired.outcome.membership.id, account.membership.id);
  assert.deepEqual(JSON.parse(Buffer.from(paired.outcome.accessToken.split('.')[1],'base64url')).amr,['qr']);
  assert.equal((await mobile.getMe(paired.outcome.accessToken)).membership.id, account.membership.id);
  assert.equal((await mobile.pollQrHandoff(id,secret)).status,'expired');
  await assert.rejects(mobile.createQrHandoff(paired.outcome.accessToken), e => e.statusCode === 403);
  const rotated = await mobile.refresh(paired.outcome.refreshToken);
  assert.deepEqual(JSON.parse(Buffer.from(rotated.accessToken.split('.')[1],'base64url')).amr,['qr']);
  const next = await desktop.createQrHandoff(bearer);
  await mobile.claimQrHandoff({...claim,handoffId:next.handoffId,scanToken:next.scanToken});
  await desktop.decideQrHandoff(bearer,next.handoffId,false);
  assert.equal((await mobile.pollQrHandoff(next.handoffId,secret)).status,'denied');
  await mobile.logout(rotated.accessToken);
  assert.equal((await desktop.getMe(bearer)).membership.id,account.membership.id);
  console.log(JSON.stringify({result:'PASS', qr:'original desktop/mobile auth SDK and QR URL codec over HTTPS',
    asserted:['owner-only URL','independent device identity','visible approval request','duplicate claim denied',
      'independent poll proof','approved once','QR method persists across refresh','denial','independent logout'],
    physicalScan:false}));
}
