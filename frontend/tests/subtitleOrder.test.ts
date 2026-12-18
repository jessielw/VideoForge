import assert from 'node:assert/strict'
import { test } from 'node:test'
import { languageMatches, sortSubtitles, type Sortable } from '../src/lib/subtitleOrder.ts'

const T = (language: string, title = ''): Sortable => ({ language, title })
const ids = (list: Sortable[]) => list.map((t) => `${t.language}${t.title ? `:${t.title}` : ''}`)
const sort = (list: Sortable[], by: 'language' | 'title', first: string[]) =>
  ids(sortSubtitles(list, by, first, (t) => t))

test('languages first lead in their order, the rest go A-Z by language name', () => {
  const list = [T('es'), T('und'), T('de'), T('en-US', 'SDH'), T('ja'), T('en'), T('ar')]
  assert.deepEqual(sort(list, 'language', ['en']), ['en-US:SDH', 'en', 'ar', 'de', 'ja', 'es', 'und'])
  assert.deepEqual(sort(list, 'language', ['ja', 'en']), ['ja', 'en-US:SDH', 'en', 'ar', 'de', 'es', 'und'])
  assert.deepEqual(sort(list, 'language', []), ['ar', 'en-US:SDH', 'en', 'de', 'ja', 'es', 'und'])
})

test('one language keeps its tracks in their current order', () => {
  const list = [T('fr', 'b'), T('en', 'Forced'), T('fr', 'a'), T('en', 'Full')]
  assert.deepEqual(sort(list, 'language', ['en']), ['en:Forced', 'en:Full', 'fr:b', 'fr:a'])
})

test('by title: an untitled track sorts by its language name', () => {
  const list = [
    T('yue', 'Chinese (Cantonese)'),
    T('zh', 'Chinese (Mandarin)'),
    T('de'),
    T('en', 'English'),
    T('ko', 'Korean'),
  ]
  assert.deepEqual(sort(list, 'title', ['en']), [
    'en:English',
    'yue:Chinese (Cantonese)',
    'zh:Chinese (Mandarin)',
    'de',
    'ko:Korean',
  ])
  // the user's titles or the languages' names: Cantonese (yue) titled Chinese (Cantonese) sorts by C-h
  // by title and before Catalan by language
  const cantonese = [T('ca', 'Catalan'), T('yue', 'Chinese (Cantonese)')]
  assert.deepEqual(sort(cantonese, 'title', []), ['ca:Catalan', 'yue:Chinese (Cantonese)'])
  assert.deepEqual(sort(cantonese, 'language', []), ['yue:Chinese (Cantonese)', 'ca:Catalan'])
})

test('a base language takes its regions; a region only itself', () => {
  assert.ok(languageMatches('en-US', 'en'))
  assert.ok(languageMatches('EN', 'en'))
  assert.ok(!languageMatches('es-ES', 'es-419'))
  assert.ok(languageMatches('es-419', 'es-419'))
  assert.ok(!languageMatches('en', ''))
  const list = [T('es-ES'), T('es-419'), T('en')]
  assert.deepEqual(sort(list, 'language', ['es-419']), ['es-419', 'en', 'es-ES'])
})
