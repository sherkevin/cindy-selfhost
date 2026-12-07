// The official desktop/mobile SDK and QR codec, using one operator-owned HTTPS origin.
import assert from 'node:assert/strict';
import { createHash, randomBytes, randomUUID } from 'node:crypto';

export async function verifyDesktopQrFlow(sdk, desktop, webToken, apiOrigin, transport) {
  // P0: an unauthenticated desktop creates the request; a personal Web session
  // claims and approves it; only the desktop's private polling secret can collect
  // the one-time session. This exercises the dedicated desktop QR client over
  // the same HTTPS edge as the retained native-app direction above.
  const baseUrl = apiOrigin.href.replace(/\/$/, '');
  const web = new sdk.CindyAuthClient({ baseUrl, region: 'global',
    clientType: 'web', deviceId: randomUUID(), fetch: transport });
  const desktopQr = new sdk.DesktopQrLoginClient({ baseUrl, clientType: 'desktop',
    deviceId: randomUUID(), fetch: transport });
  const webQr = new sdk.DesktopQrLoginClient({ baseUrl, clientType: 'web',
    deviceId: randomUUID(), fetch: transport });
  const pollSecret = randomBytes(32).toString('base64url');
  const pollSecretHash = createHash('sha256').update(pollSecret).digest('base64url');
  const created = await desktopQr.createDesktopQrHandoff({
    pollSecretHash, deviceName: 'Project workstation', platform: 'linux',
  });
  const link = sdk.encodeDesktopQrLoginUrl(apiOrigin.href, {
    region: created.region, handoffId: created.handoffId, scanToken: created.scanToken,
    deviceName: 'Project workstation', platform: 'linux',
  });
  const uri = new URL(link);
  assert.equal(uri.origin, apiOrigin.origin);
  assert.equal(uri.pathname, '/device-sign-in/');
  assert.equal(uri.search, '');
  assert(uri.hash.startsWith('#cindy_desktop='));
  assert.equal(sdk.decodeDesktopQrLoginUrl(link).handoffId, created.handoffId);

  const page = await fetch(link, { redirect: 'error' });
  assert.equal(page.headers.get('referrer-policy'), 'no-referrer');
  assert.equal(page.headers.get('cache-control'), 'no-store');
  const text = await page.text();
  assert(text.includes('扫码登录'));
  assert(!text.includes(created.scanToken));

  const inspected = await desktopQr.inspectDesktopQrHandoff(created.handoffId, created.scanToken);
  assert.equal(inspected.status, 'pending');
  assert.equal(inspected.deviceName, 'Project workstation');
  assert.equal((await web.getMe(webToken)).membership.kind, 'personal');

  assert.equal((await webQr.claimDesktopQrHandoff(webToken, created.handoffId, created.scanToken)).status, 'claimed');
  await assert.rejects(
    () => webQr.claimDesktopQrHandoff(webToken, created.handoffId, created.scanToken),
    (error) => error.statusCode === 409,
  );
  await assert.rejects(
    () => webQr.claimDesktopQrHandoff('not-a-web-session', created.handoffId, created.scanToken),
    (error) => error.statusCode === 401,
  );

  await webQr.decideDesktopQrHandoff(webToken, created.handoffId, created.scanToken, true);
  const paired = await desktopQr.pollDesktopQrHandoff(created.handoffId, pollSecret);
  assert.equal(paired.status, 'approved');
  assert.equal(paired.outcome.membership.id, (await web.getMe(webToken)).membership.id);
  assert.equal((await desktop.getMe(paired.outcome.accessToken)).membership.kind, 'personal');
  assert.equal((await desktopQr.pollDesktopQrHandoff(created.handoffId, pollSecret)).status, 'expired');
  await assert.rejects(
    () => desktopQr.pollDesktopQrHandoff(created.handoffId, 'x'.repeat(43)),
    (error) => error.statusCode === 401,
  );

  const desktopClaim = await desktopQr.createDesktopQrHandoff({
    pollSecretHash, deviceName: 'Project workstation', platform: 'linux',
  });
  await assert.rejects(
    () => desktopQr.claimDesktopQrHandoff(paired.outcome.accessToken, desktopClaim.handoffId, desktopClaim.scanToken),
    (error) => error.statusCode === 403,
  );
  await desktopQr.cancelDesktopQrHandoff(desktopClaim.handoffId, pollSecret);

  const cancelled = await desktopQr.createDesktopQrHandoff({
    pollSecretHash, deviceName: 'Project workstation', platform: 'linux',
  });
  await desktopQr.cancelDesktopQrHandoff(cancelled.handoffId, pollSecret);
  assert.equal((await desktopQr.pollDesktopQrHandoff(cancelled.handoffId, pollSecret)).status, 'cancelled');
  await assert.rejects(
    () => webQr.claimDesktopQrHandoff(webToken, cancelled.handoffId, cancelled.scanToken),
    (error) => error.statusCode === 409,
  );

  const final = await desktopQr.createDesktopQrHandoff({
    pollSecretHash, deviceName: 'Project workstation', platform: 'linux',
  });
  await webQr.claimDesktopQrHandoff(webToken, final.handoffId, final.scanToken);
  await webQr.decideDesktopQrHandoff(webToken, final.handoffId, final.scanToken, false);
  assert.equal((await desktopQr.pollDesktopQrHandoff(final.handoffId, pollSecret)).status, 'denied');

  console.log(JSON.stringify({ result: 'PASS', desktopQr: 'official HTTPS mobile-web confirmation',
    asserted: ['unauthenticated create', 'fragment URL codec', 'official page headers', 'web claim', 'duplicate claim denied',
      'wrong/unauthorized session denied', 'desktop poll secret', 'approved once', 'cancel', 'denial'] }));
}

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
