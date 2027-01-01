import assert from 'node:assert/strict'
import test from 'node:test'
import {
  jolpicaDriverTableSeason,
  jolpicaStandingsList,
  jolpicaStandingsSeason,
  previousJolpicaSeason,
} from './jolpica-season.ts'

test('previousJolpicaSeason steps back one championship year', () => {
  assert.equal(previousJolpicaSeason('2027'), '2026')
  assert.equal(previousJolpicaSeason(2027), '2026')
  assert.equal(previousJolpicaSeason('1950'), null)
  assert.equal(previousJolpicaSeason(''), null)
  assert.equal(previousJolpicaSeason(undefined), null)
})

test('empty current standings payload still exposes the rolled season', () => {
  const payload = {
    MRData: {
      StandingsTable: { season: '2027', round: null, StandingsLists: [] },
    },
  }
  assert.equal(jolpicaStandingsSeason(payload), '2027')
  assert.equal(jolpicaStandingsList(payload), null)
})

test('populated standings payload returns the first list', () => {
  const payload = {
    MRData: {
      StandingsTable: {
        season: '2026',
        StandingsLists: [{ season: '2026', round: '23', DriverStandings: [{ position: '1' }] }],
      },
    },
  }
  assert.equal(jolpicaStandingsSeason(payload), '2026')
  assert.equal(jolpicaStandingsList(payload)?.round, '23')
})

test('empty current driver table still exposes the rolled season', () => {
  const payload = {
    MRData: {
      DriverTable: { season: '2027', constructorId: 'ferrari', Drivers: [] },
    },
  }
  assert.equal(jolpicaDriverTableSeason(payload), '2027')
})
