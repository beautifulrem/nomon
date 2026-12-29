// Each letter is one square stone. What makes it a letter is what light gets
// through: thin blades, the shape of a sundial's pointer, and one round sun.
const SQUARE = "M0 0H100V100H0Z";
export const LETTERS = {
  N: SQUARE + "M38 0H70V58ZM30 42V100H62Z",
  O: SQUARE + "M50 24A26 26 0 0 1 50 76A26 26 0 0 1 50 24Z",
  M: SQUARE + "M32 0H68L50 42ZM24 36V100H46ZM76 36V100H54Z",
};
export const WORD = "NOMON";
