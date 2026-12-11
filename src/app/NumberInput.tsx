import { useState, type InputHTMLAttributes } from 'react';
import { parseNumber } from '../model/parseNumber';

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, 'value' | 'onChange' | 'type'> & {
  /** The committed value; undefined or '' shows an empty box. */
  value: number | string | undefined;
  /**
   * Called on every keystroke with the number typed so far, or undefined while the text is not
   * a number, along with the text itself. On blur, text that never became a number is dropped
   * and this is called once more with (undefined, '').
   */
  onChange(value: number | undefined, text: string): void;
};

/**
 * A text box for a number. It keeps what is being typed as text while it has focus, so the
 * steps on the way to a number ("-", "1.", "2e") are not rewritten under the cursor, which is
 * what happens when the box is bound straight to the parsed value.
 */
export function NumberInput({ value, onChange, onBlur, ...rest }: Props) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <input
      inputMode="decimal"
      autoComplete="off"
      spellCheck={false}
      {...rest}
      type="text"
      value={draft ?? String(value ?? '')}
      onChange={(e) => {
        const text = e.target.value;
        setDraft(text);
        onChange(parseNumber(text), text);
      }}
      onBlur={(e) => {
        if (draft !== null && draft.trim() !== '' && parseNumber(draft) === undefined)
          onChange(undefined, '');
        setDraft(null);
        onBlur?.(e);
      }}
    />
  );
}
