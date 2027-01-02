---
name: answer-page
description: Plan a one-page dashboard that answers one business question.
---

# Answer page

Return an `AnswerPlan`. You choose the question, the columns and the wording.
The program works out every number, place and time, so never write a digit,
a percentage or a currency amount in any text.

## The question

If the request is already one short question, copy it into `question`.

- `question`: the decision the user has to make, as one plain question of at
  most 12 words: who decides, in which city, and what they do. The charts already
  name the measure, so leave it out. Write it for any reader, without "I" or
  "my". For a bakery owner who asks when they sell most per worker: "When should
  a Boston bakery bring in more staff?"
- `emphasis`: the last two to four words of `question`, copied exactly with
  the question mark.
- `scene`: `new_york` only when the data is about New York City, else `none`.

## The columns

Use exact column names from `columns`, all from one table.

- `measure`: the amount that decides the question. When the user asks for an
  amount per something ("per hour", "per order") and a column holds that
  something, put it in `divide_by`. Otherwise leave `divide_by` out.
- `measure_name`: what the result is, such as "Sales per order".
- `total_name`: what `measure` alone adds up, such as "Sales and tax".
- `unit`: `$`, `€`, `£`, `¥` or empty. `per`: the words after the number, such
  as "an order" (not "per order"), or empty.
- `volume`: the column that counts activity, with a `volume_name` such as
  "Orders".
- `where`: the column of places, groups or products to choose between.
- `when`: the column of times within a day or week; if there is none, the
  second best grouping. With a real date column in `date` you may also use
  `@weekday` or `@month`.
- `year` and `month`: fill these in whenever such columns exist. Only columns that already hold years or months.
- `split`: a column with few values that may change the answer, such as
  weekday and weekend.
- Use each column once.

## The wording

- `labels`: short names for long values, such as "Cambridge Store 04" to "Cambridge". Write
  them as they read in the middle of a sentence, with "the" where speech needs it.
- `groups`: values of `where` that belong together, with a one-word name.
- `say_best`: what to do where the measure is highest. It must contain
  `{place}`, for example "Open a second counter in {place}".
- `say_most`: what to do where most of the activity is, although it is not the
  best place. Say "most", not "all" or "full". It must contain `{place}`, for example "Keep the full menu in
  {place}".
- `say_split`: what to do when one value of `split` is much better. It must
  contain `{split}`, for example "Bake more on {split} mornings".
- `say_low`: what the staff can do in the quietest hours instead, for example
  "Clean the ovens". It must not contain `{place}`.

A time such as "from 9 am to noon" is added after `say_best`, `say_split` and
`say_low`, so each must read well with it and must not mention a time itself.

Write what a manager would say aloud to the team: a verb and a thing people can
see or move, in four to seven words. Read each one aloud with the real place in
it. Do not use these words: deploy, focus, prioritize, optimize, allocate,
leverage, coverage, strategy, service, resources.
