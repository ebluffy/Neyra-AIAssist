// @vitest-environment jsdom
import React from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  TurnStatsFooter,
  callsLabel,
  formatDurationMs,
  formatModelName,
  formatTokensPerSecond,
} from './turn-stats';

afterEach(cleanup);

const stats = {
  duration_ms: 8400,
  llm_ms: 7200,
  output_tokens: 240,
  tokens_per_second: 33.3,
  lanes: {
    brain: { calls: 1, duration_ms: 3100, model: 'opencode-go/deepseek-v4.1-flash' },
    talk: { calls: 1, duration_ms: 2600, model: 'opencode/qwen3.8-27b', output_tokens: 240 },
    memory: { calls: 2, duration_ms: 1500, model: 'opencode-go/deepseek-v4.1-flash' },
  },
};

describe('turn stats footer', () => {
  it('formats duration, model and speed for the subtitle', () => {
    expect(formatDurationMs(8400)).toBe('8,4 с');
    expect(formatDurationMs(62000)).toBe('1 мин 2 с');
    expect(formatDurationMs(120)).toBe('120 мс');
    expect(formatDurationMs(999.6)).toBe('1,0 с');
    expect(formatDurationMs(59_999)).toBe('1 мин 0 с');
    expect(formatDurationMs(119_600)).toBe('2 мин 0 с');
    expect(callsLabel(1)).toBe('1 вызов');
    expect(callsLabel(2)).toBe('2 вызова');
    expect(callsLabel(5)).toBe('5 вызовов');
    expect(callsLabel(11)).toBe('11 вызовов');
    expect(callsLabel(21)).toBe('21 вызов');
    expect(callsLabel(22)).toBe('22 вызова');
    expect(formatModelName('opencode-go/deepseek-v4.1-flash')).toBe('Deepseek V4.1 Flash');
    expect(formatTokensPerSecond(33.3)).toBe('33,3 ток/с');
  });

  it('shows the subtitle and expands per-lane timings', () => {
    const { container } = render(<TurnStatsFooter stats={stats} />);
    expect(screen.getByText('8,4 с')).toBeTruthy();
    expect(screen.getByText('33,3 ток/с')).toBeTruthy();
    const details = container.querySelector('details');
    expect(details?.open).toBe(false);
    fireEvent.click(screen.getByText('Использовано'));
    expect(details?.open).toBe(true);
    expect(screen.getAllByText('Deepseek V4.1 Flash')).toHaveLength(2);
    expect(screen.getByText('Qwen3.8 27b')).toBeTruthy();
    expect(screen.getByText('Мозг')).toBeTruthy();
    expect(screen.getByText('Разговор')).toBeTruthy();
    expect(screen.getByText('Память')).toBeTruthy();
    expect(screen.getByText(/2 вызова/)).toBeTruthy();
  });

  it('renders nothing when no lane has timing', () => {
    const { container } = render(<TurnStatsFooter stats={{ duration_ms: 10, llm_ms: 0, lanes: {} }} />);
    expect(container.innerHTML).toBe('');
  });
});


describe('turn stats dismissal', () => {
  it('closes the lane dropdown on an outside pointer but not on an inside one', () => {
    const { container } = render(<TurnStatsFooter stats={stats} />);
    const details = container.querySelector('details')!;
    fireEvent.click(screen.getByText('Использовано'));
    fireEvent(details, new Event('toggle', { bubbles: true }));
    expect(details.open).toBe(true);
    fireEvent.pointerDown(screen.getByText('Мозг'));
    expect(details.open).toBe(true);
    fireEvent.pointerDown(document.body);
    expect(details.open).toBe(false);
  });

  it('closes the lane dropdown on Escape and returns focus to the summary', () => {
    const { container } = render(<TurnStatsFooter stats={stats} />);
    const details = container.querySelector('details')!;
    const summary = screen.getByText('Использовано');
    fireEvent.click(summary);
    fireEvent(details, new Event('toggle', { bubbles: true }));
    summary.focus();
    fireEvent.keyDown(summary, { key: 'Escape' });
    expect(details.open).toBe(false);
    expect(document.activeElement).toBe(summary);
  });
});


describe('turn stats escape layering', () => {
  it('ignores Escape when focus is outside the details', () => {
    const { container } = render(<TurnStatsFooter stats={stats} />);
    const details = container.querySelector('details')!;
    const summary = screen.getByText('Использовано');
    fireEvent.click(summary);
    fireEvent(details, new Event('toggle', { bubbles: true }));
    expect(details.open).toBe(true);
    const outside = document.createElement('input');
    document.body.appendChild(outside);
    outside.focus();
    fireEvent.keyDown(outside, { key: 'Escape' });
    expect(details.open).toBe(true);
    outside.remove();
  });

  it('does not steal Escape from an open modal', () => {
    const { container } = render(<TurnStatsFooter stats={stats} />);
    const details = container.querySelector('details')!;
    const summary = screen.getByText('Использовано');
    fireEvent.click(summary);
    fireEvent(details, new Event('toggle', { bubbles: true }));
    const modal = document.createElement('div');
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    document.body.appendChild(modal);
    summary.focus();
    fireEvent.keyDown(summary, { key: 'Escape' });
    expect(details.open).toBe(true);
    modal.remove();
  });

  it('does not subscribe to document events while closed', () => {
    const add = vi.spyOn(document, 'addEventListener');
    render(<TurnStatsFooter stats={stats} />);
    const calls = add.mock.calls.map(([name]) => name);
    expect(calls).not.toContain('pointerdown');
    expect(calls).not.toContain('keydown');
    add.mockRestore();
  });
});


describe('turn stats escape propagation', () => {
  it('stops the escape from reaching window handlers', () => {
    const windowSpy = vi.fn();
    window.addEventListener('keydown', windowSpy);
    try {
      const { container } = render(<TurnStatsFooter stats={stats} />);
      const details = container.querySelector('details')!;
      const summary = screen.getByText('Использовано');
      fireEvent.click(summary);
      fireEvent(details, new Event('toggle', { bubbles: true }));
      summary.focus();
      fireEvent.keyDown(summary, { key: 'Escape' });
      expect(details.open).toBe(false);
      expect(windowSpy).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener('keydown', windowSpy);
    }
  });

  it('lets escape reach window handlers when the dropdown is closed', () => {
    const windowSpy = vi.fn();
    window.addEventListener('keydown', windowSpy);
    try {
      render(<TurnStatsFooter stats={stats} />);
      fireEvent.keyDown(document.body, { key: 'Escape' });
      expect(windowSpy).toHaveBeenCalled();
    } finally {
      window.removeEventListener('keydown', windowSpy);
    }
  });
});
