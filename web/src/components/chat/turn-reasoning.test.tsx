// @vitest-environment jsdom
import React from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { TurnReasoning, toolLabel } from './turn-reasoning';

afterEach(cleanup);

describe('turn reasoning panel', () => {
  it('maps known tool names and keeps unknown ones visible', () => {
    expect(toolLabel('client.open_app')).toBe('Открытие приложения');
    expect(toolLabel('web_search')).toBe('Поиск в интернете');
    expect(toolLabel('custom_tool')).toBe('custom_tool');
  });

  it('expands reasoning, plan and tool calls', () => {
    const { container } = render(
      <TurnReasoning
        trace={{
          mode: 'deep_think',
          reasoning: 'сначала проверю память',
          plan: 'открыть хром и найти погоду',
          tools: [
            { name: 'client.open_app', status: 'ok', detail: 'app=chrome', duration_ms: 120 },
            { name: 'web_search', status: 'error', detail: 'query=погода' },
            { name: 'custom_tool', status: 'unknown' },
          ],
        }}
      />,
    );
    const details = container.querySelector('details');
    expect(details?.open).toBe(false);
    expect(screen.getByText('Размышление')).toBeTruthy();
    expect(screen.getByText('· 3')).toBeTruthy();
    fireEvent.click(screen.getByText('Размышление'));
    expect(details?.open).toBe(true);
    expect(screen.getByText('Deep Think')).toBeTruthy();
    expect(screen.getByText('Рассуждение')).toBeTruthy();
    expect(screen.getByText('сначала проверю память')).toBeTruthy();
    expect(screen.getByText('План')).toBeTruthy();
    expect(screen.getByText('открыть хром и найти погоду')).toBeTruthy();
    expect(screen.getByText('Открытие приложения')).toBeTruthy();
    expect(screen.getByText('app=chrome')).toBeTruthy();
    expect(screen.getByText('готово')).toBeTruthy();
    expect(screen.getByText('120 мс')).toBeTruthy();
    expect(screen.getByText('Поиск в интернете')).toBeTruthy();
    expect(screen.getByText('ошибка')).toBeTruthy();
    expect(screen.getByText('custom_tool')).toBeTruthy();
    expect(screen.getByText('неизвестно')).toBeTruthy();
  });

  it('renders tools without reasoning when brain only called tools', () => {
    render(<TurnReasoning trace={{ mode: 'tool_intent', tools: [{ name: 'apps', status: 'ok' }] }} />);
    expect(screen.getByText('Auto · инструменты')).toBeTruthy();
    expect(screen.getByText('Приложения')).toBeTruthy();
    expect(screen.queryByText('Рассуждение')).toBeNull();
  });

  it('renders nothing without visible trace body', () => {
    const { container } = render(<TurnReasoning trace={{ mode: 'deep_think' }} />);
    expect(container.innerHTML).toBe('');
  });
});
