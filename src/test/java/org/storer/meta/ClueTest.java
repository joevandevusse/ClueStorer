package org.storer.meta;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class ClueTest {

  private Clue buildClue(boolean isDailyDouble) {
    return new Clue(
        "SCIENCE",
        "J",
        0,
        "$200",
        "What is the response",
        "This is the clue text",
        isDailyDouble,
        1234,
        "2024-10-29"
    );
  }

  @Test
  void testAccessors() {
    Clue clue = buildClue(false);
    assertEquals("SCIENCE", clue.category());
    assertEquals("J", clue.round());
    assertEquals(0, clue.categoryNumber());
    assertEquals("$200", clue.clueValue());
    assertEquals("What is the response", clue.question());
    assertEquals("This is the clue text", clue.answer());
    assertFalse(clue.isDailyDouble());
    assertEquals(1234, clue.gameId());
    assertEquals("2024-10-29", clue.gameDate());
  }

  @Test
  void testIsDailyDouble() {
    assertTrue(buildClue(true).isDailyDouble());
    assertFalse(buildClue(false).isDailyDouble());
  }

  @Test
  void testToStringContainsKeyFields() {
    String str = buildClue(false).toString();
    assertTrue(str.contains("SCIENCE"));
    assertTrue(str.contains("What is the response"));
    assertTrue(str.contains("This is the clue text"));
  }
}
