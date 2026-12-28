package org.storer.meta;

/**
 * As on the show, {@code answer} is the clue that's read out and {@code question}
 * is the response. The TSV dataset uses the same names.
 */
public record Clue(
    String category,
    String round,
    int categoryNumber,
    String clueValue,
    String question,
    String answer,
    boolean isDailyDouble,
    int gameId,
    String gameDate
) {}
