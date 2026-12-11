import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseNumber } from '../model/parseNumber';
import { NumberInput } from './NumberInput';

afterEach(cleanup);

/** Types text one character at a time, as a keyboard does. */
function type(box: HTMLInputElement, text: string) {
  for (let i = 1; i <= text.length; i++)
    fireEvent.change(box, { target: { value: text.slice(0, i) } });
}

function Bound({ seen }: { seen(v: number | string): void }) {
  const [value, setValue] = useState<number | string>('');
  return (
    <NumberInput
      aria-label="n"
      value={value}
      onChange={(v) => {
        setValue(v ?? '');
        seen(v ?? '');
      }}
    />
  );
}

describe('parseNumber', () => {
  it('reads negatives, decimals and exponents', () => {
    expect(parseNumber('-60')).toBe(-60);
    expect(parseNumber('0.25')).toBe(0.25);
    expect(parseNumber('-.5')).toBe(-0.5);
    expect(parseNumber('1.')).toBe(1);
    expect(parseNumber(' 2e-3 ')).toBe(0.002);
  });
  it('is undefined for text that is not a number yet', () => {
    for (const t of ['', '-', '.', '-.', '1e', '1e-', 'abc', '1,5', '0x10'])
      expect(parseNumber(t)).toBeUndefined();
  });
});

describe('NumberInput', () => {
  it('lets a negative decimal be typed key by key', () => {
    const seen = vi.fn();
    render(<Bound seen={seen} />);
    const box = screen.getByLabelText<HTMLInputElement>('n');
    fireEvent.focus(box);
    type(box, '-');
    expect(box.value).toBe('-');
    type(box, '-0.');
    expect(box.value).toBe('-0.');
    type(box, '-0.05');
    expect(box.value).toBe('-0.05');
    expect(seen).toHaveBeenLastCalledWith(-0.05);
  });

  it('drops text that never became a number when focus leaves', () => {
    const seen = vi.fn();
    render(<Bound seen={seen} />);
    const box = screen.getByLabelText<HTMLInputElement>('n');
    fireEvent.focus(box);
    type(box, '-');
    fireEvent.blur(box);
    expect(box.value).toBe('');
    expect(seen).toHaveBeenLastCalledWith('');
  });

  it('shows the committed value again after blur', () => {
    render(<NumberInput aria-label="n" value={3} onChange={() => {}} />);
    const box = screen.getByLabelText<HTMLInputElement>('n');
    fireEvent.focus(box);
    type(box, '1e');
    expect(box.value).toBe('1e');
    fireEvent.blur(box);
    expect(box.value).toBe('3');
  });
});
