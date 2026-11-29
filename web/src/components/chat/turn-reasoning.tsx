import React from 'react';
import { AlertTriangle, Check, ChevronDown, CircleHelp, Sparkles } from 'lucide-react';
import type { TurnTrace } from '@neyra/contracts';
import { formatDurationMs } from './turn-stats';

const MODE_LABELS: Record<NonNullable<TurnTrace['mode']>, string> = {
  deep_think: 'Deep Think',
  tool_intent: 'Auto · инструменты',
  mode_always: 'Brain всегда',
  native_vision: 'Зрение',
};

// Понятные названия для внутренних и клиентских инструментов. Неизвестное
// имя показываем как есть: панель не должна скрывать, что именно вызывалось.
const TOOL_LABELS: Record<string, string> = {
  web_search: 'Поиск в интернете',
  search_web: 'Поиск в интернете',
  open_url: 'Открытие сайта',
  get_current_time: 'Текущее время',
  check_system: 'Проверка системы',
  search_memory: 'Поиск в памяти',
  recall_chat: 'История чата',
  remember_knowledge: 'Запоминание',
  get_person_info: 'Информация о человеке',
  update_person_fact: 'Обновление факта',
  propose_people_merge: 'Слияние людей',
  get_character_profile: 'Профиль персонажа',
  delegate_to_deep_logic: 'Глубокий анализ',
  create_or_edit_plugin: 'Плагин',
  apps: 'Приложения',
  open_app: 'Открытие приложения',
  list_apps: 'Список приложений',
  windows: 'Окна',
  list_windows: 'Список окон',
  focus_window: 'Переключение окна',
  close_window: 'Закрытие окна',
  media: 'Медиа',
  computer: 'Управление ПК',
  computer_snapshot: 'Снимок экрана',
  computer_click: 'Клик по экрану',
  computer_type: 'Ввод с клавиатуры',
};

const STATUS_META = {
  ok: { label: 'готово', color: 'var(--success)', Icon: Check },
  error: { label: 'ошибка', color: 'var(--danger)', Icon: AlertTriangle },
  unknown: { label: 'неизвестно', color: 'var(--text-subtle)', Icon: CircleHelp },
} as const;

export function toolLabel(name: string): string {
  const tail = name.replace(/^client[._]/, '');
  return TOOL_LABELS[tail] ?? TOOL_LABELS[name] ?? name;
}

export function TurnReasoning({ trace }: { trace: TurnTrace }) {
  const tools = trace.tools ?? [];
  const hasBody = Boolean(trace.reasoning || trace.plan || tools.length);
  if (!hasBody) return null;
  return (
    <details className="relative group mb-1.5" data-testid="turn-reasoning">
      <summary className="list-none cursor-pointer inline-flex items-center gap-1 rounded px-1 -ml-1 text-[11px] leading-4 text-[var(--text-subtle)] hover:bg-[var(--surface-3)] hover:text-[var(--text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)]">
        <Sparkles size={11} aria-hidden="true" />
        Размышление
        {tools.length > 0 && (
          <span className="text-[var(--text-subtle)]" aria-label={`Инструментов: ${tools.length}`}>
            · {tools.length}
          </span>
        )}
        <ChevronDown size={11} aria-hidden="true" className="transition-transform group-open:rotate-180" />
      </summary>
      <div className="absolute left-0 z-20 mt-1 w-[min(560px,calc(100vw-2rem))] max-h-[360px] overflow-y-auto rounded-[var(--radius)] border border-[var(--border)] bg-[var(--surface-2)] p-3 shadow-lg">
        {trace.mode && (
          <div className="mb-2 text-[10px] uppercase tracking-wide text-[var(--text-subtle)]">
            {MODE_LABELS[trace.mode]}
          </div>
        )}
        {trace.reasoning && (
          <section className="mb-2 last:mb-0">
            <h4 className="mb-1 text-[11px] font-medium text-[var(--text)]">Рассуждение</h4>
            <pre className="whitespace-pre-wrap break-words font-sans text-[11px] leading-4 text-[var(--text-muted)]">
              {trace.reasoning}
            </pre>
          </section>
        )}
        {trace.plan && (
          <section className="mb-2 last:mb-0">
            <h4 className="mb-1 text-[11px] font-medium text-[var(--text)]">План</h4>
            <pre className="whitespace-pre-wrap break-words font-sans text-[11px] leading-4 text-[var(--text-muted)]">
              {trace.plan}
            </pre>
          </section>
        )}
        {tools.length > 0 && (
          <section>
            <h4 className="mb-1 text-[11px] font-medium text-[var(--text)]">Инструменты</h4>
            <ul className="flex flex-col gap-1">
              {tools.map((tool, index) => {
                const meta = tool.status ? STATUS_META[tool.status] : null;
                return (
                  <li
                    key={`${tool.name}-${index}`}
                    className="flex items-start justify-between gap-3 text-[11px] leading-4"
                  >
                    <span className="flex min-w-0 flex-col">
                      <span className="truncate text-[var(--text)]" title={tool.name}>
                        {toolLabel(tool.name)}
                      </span>
                      {tool.detail && (
                        <span className="truncate text-[var(--text-subtle)]" title={tool.detail}>
                          {tool.detail}
                        </span>
                      )}
                    </span>
                    <span className="shrink-0 tabular-nums text-[var(--text-muted)]">
                      {meta && (
                        <span className="inline-flex items-center gap-1" style={{ color: meta.color }}>
                          <meta.Icon size={10} aria-hidden="true" />
                          {meta.label}
                        </span>
                      )}
                      {tool.duration_ms !== undefined && (
                        <span className="ml-1">{formatDurationMs(tool.duration_ms)}</span>
                      )}
                    </span>
                  </li>
                );
              })}
            </ul>
          </section>
        )}
      </div>
    </details>
  );
}
