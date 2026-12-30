import { HttpClient, HttpParams } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { Observable } from 'rxjs';

import {
  AuthStatus,
  BinanceAccount,
  BinanceStatus,
  CandidateChat,
  ExecutionMode,
  ModeInfo,
  Position,
  PositionDetail,
  SettingsUpdate,
  Signal,
  SignalDetail,
  Source,
  SourcePerformance,
  Summary,
  TelegramStatus,
  TradeEvent,
  TradingSettings,
  WaitingEntry,
} from './models';

const CONN = '/api/v1/connections';

@Injectable({ providedIn: 'root' })
export class Api {
  private readonly http = inject(HttpClient);

  authStatus(): Observable<AuthStatus> {
    return this.http.get<AuthStatus>('/api/v1/auth/status');
  }

  login(tenantId: string, password: string): Observable<AuthStatus> {
    return this.http.post<AuthStatus>('/api/v1/auth/login', { tenant_id: tenantId, password });
  }

  logout(): Observable<void> {
    return this.http.post<void>('/api/v1/auth/logout', {});
  }

  mode(): Observable<ModeInfo> {
    return this.http.get<ModeInfo>('/api/v1/trading/mode');
  }

  setMode(mode: ExecutionMode, confirm?: string, password?: string): Observable<ModeInfo> {
    return this.http.put<ModeInfo>('/api/v1/trading/mode', { mode, confirm, password });
  }

  emergencyStop(): Observable<ModeInfo> {
    return this.http.post<ModeInfo>('/api/v1/trading/emergency-stop', {});
  }

  summary(): Observable<Summary> {
    return this.http.get<Summary>('/api/v1/summary');
  }

  positions(status: 'OPEN' | 'CLOSED', limit = 200, sourceId?: string): Observable<Position[]> {
    let params = new HttpParams().set('status', status).set('limit', limit);
    if (sourceId) {
      params = params.set('source_id', sourceId);
    }
    return this.http.get<Position[]>('/api/v1/positions', { params });
  }

  waitingEntries(): Observable<WaitingEntry[]> {
    return this.http.get<WaitingEntry[]>('/api/v1/entries/waiting');
  }

  performance(): Observable<SourcePerformance[]> {
    return this.http.get<SourcePerformance[]>('/api/v1/sources/performance');
  }

  position(id: string): Observable<PositionDetail> {
    return this.http.get<PositionDetail>(`/api/v1/positions/${id}`);
  }

  signals(status?: string, limit = 200): Observable<Signal[]> {
    let params = new HttpParams().set('limit', limit);
    if (status) {
      params = params.set('status', status);
    }
    return this.http.get<Signal[]>('/api/v1/signals', { params });
  }

  signal(id: string): Observable<SignalDetail> {
    return this.http.get<SignalDetail>(`/api/v1/signals/${id}`);
  }

  settings(): Observable<TradingSettings> {
    return this.http.get<TradingSettings>('/api/v1/settings');
  }

  updateSettings(changes: SettingsUpdate): Observable<TradingSettings> {
    return this.http.put<TradingSettings>('/api/v1/settings', changes);
  }

  settingsHistory(): Observable<TradeEvent[]> {
    return this.http.get<TradeEvent[]>('/api/v1/settings/history');
  }

  sources(): Observable<Source[]> {
    return this.http.get<Source[]>('/api/v1/sources');
  }

  addSource(chatId: string, name: string): Observable<Source> {
    return this.http.post<Source>('/api/v1/sources', { external_chat_id: chatId, name });
  }

  updateSource(id: string, changes: { enabled?: boolean; name?: string }): Observable<Source> {
    return this.http.patch<Source>(`/api/v1/sources/${id}`, changes);
  }

  candidates(): Observable<CandidateChat[]> {
    return this.http.get<CandidateChat[]>('/api/v1/sources/candidates');
  }

  binance(): Observable<BinanceStatus> {
    return this.http.get<BinanceStatus>(`${CONN}/binance`);
  }

  saveBinance(apiKey: string, apiSecret: string): Observable<BinanceStatus> {
    return this.http.put<BinanceStatus>(`${CONN}/binance`, { api_key: apiKey, api_secret: apiSecret });
  }

  removeBinance(): Observable<void> {
    return this.http.delete<void>(`${CONN}/binance`);
  }

  binanceAccount(): Observable<BinanceAccount> {
    return this.http.get<BinanceAccount>(`${CONN}/binance/account`);
  }

  telegram(): Observable<TelegramStatus> {
    return this.http.get<TelegramStatus>(`${CONN}/telegram`);
  }

  saveTelegramCredentials(apiId: number, apiHash: string): Observable<TelegramStatus> {
    return this.http.put<TelegramStatus>(`${CONN}/telegram/credentials`, { api_id: apiId, api_hash: apiHash });
  }

  telegramStart(phone: string): Observable<TelegramStatus> {
    return this.http.post<TelegramStatus>(`${CONN}/telegram/login/start`, { phone });
  }

  telegramCode(code: string): Observable<TelegramStatus> {
    return this.http.post<TelegramStatus>(`${CONN}/telegram/login/code`, { code });
  }

  telegramPassword(password: string): Observable<TelegramStatus> {
    return this.http.post<TelegramStatus>(`${CONN}/telegram/login/password`, { password });
  }

  telegramCancel(): Observable<TelegramStatus> {
    return this.http.post<TelegramStatus>(`${CONN}/telegram/login/cancel`, {});
  }

  telegramLogout(): Observable<TelegramStatus> {
    return this.http.post<TelegramStatus>(`${CONN}/telegram/logout`, {});
  }
}
