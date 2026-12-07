import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import * as QRCode from 'qrcode';
import { LOGIN_COLORS, LOADING_RING } from './loginDesignTokens';
import { LoginBackButton, LoginLoadingRing, LoginPanel, LoginTextLink, LoginTitleBlock } from './LoginControls';

import type { DesktopQrLoginState } from '../../../shared/authIpc';

type DesktopQrState = DesktopQrLoginState;

/**
 * P0 desktop QR login: the unauthenticated computer shows a single-use code;
 * the phone scans it, opens the official web page, signs in as a personal web
 * session and explicitly approves the request.  The code and the polling
 * secret never cross the renderer boundary — this panel only receives the QR
 * payload and public expiry/status text from main.
 */
export function DesktopQrLoginPanel({
  state,
  onCancel,
  onRefresh,
}: {
  state: DesktopQrState;
  onCancel: () => void;
  onRefresh: () => void;
}) {
  const { t } = useTranslation();
  const [qrDataUrl, setQrDataUrl] = useState<string | null>(null);
  const [qrFailed, setQrFailed] = useState(false);
  const showQr = state.phase === 'waiting' || state.phase === 'claimed';

  useEffect(() => {
    let active = true;
    setQrDataUrl(null);
    setQrFailed(false);
    if (!showQr || !state.payload) return () => { active = false; };
    void QRCode.toDataURL(state.payload, { margin: 2, width: 240 })
      .then((dataUrl) => {
        if (active) setQrDataUrl(dataUrl);
      })
      .catch(() => {
        if (active) setQrFailed(true);
      });
    return () => {
      active = false;
    };
  }, [showQr, state.payload]);

  const statusKey =
    state.phase === 'expired'
      ? 'login.qr.expired'
      : state.phase === 'denied'
        ? 'login.qr.denied'
        : state.phase === 'cancelled'
          ? 'login.qr.cancelled'
          : state.phase === 'claimed'
            ? 'login.qr.claimed'
            : 'login.qr.waiting';
  const canRefresh = qrFailed || state.phase === 'expired' || state.phase === 'denied' || state.phase === 'cancelled';

  return (
    <LoginPanel testId="login-panel-desktop-qr">
      <LoginBackButton label={t('login.cancel')} onClick={onCancel} />
      <LoginTitleBlock title={t('login.qr.title')} subtitle={t('login.qr.subtitle')} />
      {showQr && qrDataUrl ? (
        <img
          data-testid="login-qr-image"
          src={qrDataUrl}
          alt={t('login.qr.imageAlt')}
          className="absolute select-none"
          style={{ left: 220, top: 140, width: 240, height: 240 }}
          draggable={false}
        />
      ) : showQr && !qrFailed ? (
        <LoginLoadingRing y={LOADING_RING.yPreparing} label={t('login.working')} />
      ) : null}
      <div
        data-testid="login-qr-status"
        aria-live="polite"
        className="absolute text-center"
        style={{
          left: 0,
          top: 394,
          width: 680,
          fontSize: 20,
          lineHeight: '24px',
          color: qrFailed ? 'var(--error-fg-strong)' : LOGIN_COLORS.secondaryText,
        }}
      >
        {qrFailed ? t('login.qr.renderFailed') : t(statusKey)}
      </div>
      {canRefresh ? (
        <LoginTextLink top={430} testId="login-qr-refresh" onClick={onRefresh}>
          {t('login.qr.refresh')}
        </LoginTextLink>
      ) : null}
    </LoginPanel>
  );
}
