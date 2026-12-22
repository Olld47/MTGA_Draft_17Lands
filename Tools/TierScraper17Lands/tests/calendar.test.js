/** @jest-environment jsdom */
const fs = require('fs');
const path = require('path');

test('the calendar can reach February from the 31st in either direction', () => {
    const source = fs.readFileSync(path.join(__dirname, '../../../server/templates/calendar.js'), 'utf8');
    // calendar.js renders month labels through I18N, which the real page loads
    // from i18n.js first. Execute it in a jsdom window like releaseRendering.test.js.
    const i18nSource = fs.readFileSync(path.join(__dirname, '../../../server/templates/i18n.js'), 'utf8');
    const fakeWindow = { location: { search: '' }, I18N: undefined };
    new Function('window', 'document', i18nSource)(fakeWindow, document);
    document.body.innerHTML = '<button id="prev-month"></button><button id="next-month"></button>' +
        '<div id="month-label"></div><div id="calendar-grid"></div>';
    const setDate = new Function('document', 'fetch', 'I18N', source +
        '\nreturn date => { currentDate = date; };')(document, () => new Promise(() => {}), fakeWindow.I18N);
    document.dispatchEvent(new Event('DOMContentLoaded'));
    setDate(new Date(2026, 0, 31));
    document.getElementById('next-month').click();
    expect(document.getElementById('month-label').textContent).toBe('February 2026');
    setDate(new Date(2026, 2, 31));
    document.getElementById('prev-month').click();
    expect(document.getElementById('month-label').textContent).toBe('February 2026');
});
