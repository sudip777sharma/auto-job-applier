# Known issues

What is known to be missing or weak, most important first.

## Jobs
1. **Only companies on Greenhouse, Lever and Ashby are read.** Others, such as those on Workday, are not on the long list.
2. **Fit is judged by words.** A posting that describes a skill without naming it scores too low.

## Sending
3. **Greenhouse mostly mails a code** when the application comes from the app's browser. You type it in the app's window. The helper in your own Chrome may avoid that. It has filled one real form, but none has been sent with it yet.
4. **The helper covers Lever and Greenhouse** on their own addresses. A company that shows its Greenhouse form inside its own site is filled in the app's browser.
5. **The helper is an unpacked extension.** It works only while Chrome's developer mode is on, and Chrome shows a reminder about that now and then. After an update it reloads itself.
6. **When the connection breaks while the resume uploads**, Greenhouse's page waits forever and says nothing. The app and the helper then load the page again and fill it anew, at most twice. After that the app asks you to attach it.
7. **Workday, SmartRecruiters, SuccessFactors, Taleo** and other sites that want an account first are not covered.
8. **When the app stops during the press that sends**, it never presses again. The tracker says "not confirmed", and you check your mail.

## Answers
9. **Qwen is slow on this laptop**: 9 to 21 seconds per call. It is asked for scales and texts only.
10. **A written answer uses lines from your resume**, so it is true but plain. A question about something your resume doesn't say comes to you.
11. **A statement you tick or untick in your own Chrome isn't learned.** Other changes there are.
12. **Two openings with the same title, company and city** count as one job.

## Browser
13. **Two windows need more memory than one.** `AJA_SECOND_BROWSER=0` goes back to one.
14. **A form inside a frame** is filled only when the frame's own address is on an approved site.
15. **Forms with several pages** are followed for up to ten steps, and only where "Next" can't send anything.
16. **The block on sending while "Next" is pressed** covers the page's own ways to send. It can't reach into a frame of another site, or a page that kept an earlier copy of the browser's functions.

## Running it
17. **The review of a page that changes by itself** (a clock, a counter) has to be repeated after each change.
18. **The link with the launch key changes at every start.** A bookmark of the plain address gets no data.
19. **The embedding model and Mirage are optional.** Without them the app searches by words, and shows no picture evidence.
