# Voice recording script (H1)

Read each line naturally, once, at normal speaking volume. Pause about 1 s between lines.
Record on a phone (voice memo app is fine), mono if possible. Do one pass in a quiet room and one
pass near noise (a fan on high, an open window by a road). Name files
`<speaker-id>_<quiet|noisy>_<device>.m4a`. Upload to the team Drive, never to git, and add a
row to `manifest.csv`. Get each speaker's written OK to use the recording for testing.

Generated from `companion/tests/intent/fixtures/synthetic.jsonl` (ids in brackets) plus the
confirmation and stop words.

1. drone three orbit two o'clock five zero zero radius three zero  `[cmd-0172]`
2. day mode  `[hud-0710]`
3. cancel  `[resp-0692]`
4. drone one fire the vehicle  `[rej-0526]`
5. drone one orbit grid six one four two three  `[sa-0656]`
6. drone two land  `[cmd-0020]`
7. drone four hold position  `[stop-0490]`
8. drone four follow viking one three  `[cmd-0028]`
9. drone one follow viking one three  `[cmd-0056]`
10. drone one watch N A I one altitude forty  `[cmd-0205]`
11. drone two status  `[qry-0729]`
12. map one k  `[hud-0720]`
13. drone one land  `[cmd-0023]`
14. drone four search grid seven eight nine six four zero zero zero seven five  `[cmd-0005]`
15. show drone one  `[hud-0724]`
16. drone two orbit  `[sa-0678]`
17. say again  `[resp-0700]`
18. drone one move to my position altitude eighty  `[cmd-0211]`
19. drone one hold  `[stop-0473]`
20. dismiss  `[resp-0698]`
21. night mode  `[hud-0708]`
22. drone one launch to four zero meters  `[cmd-0155]`
23. drone four return home  `[cmd-0217]`
24. details  `[resp-0702]`
25. brighter  `[hud-0712]`
26. drone one circle two fifty west of nai two radius three zero zero altitude eight zero  `[cmd-0037]`
27. declutter  `[hud-0706]`
28. drone one move to viking one three altitude five zero meters  `[cmd-0138]`
29. drone one observe my position radius one hundred  `[cmd-0040]`
30. map five hundred  `[hud-0718]`
31. map two k  `[hud-0722]`
32. drone two r t b  `[cmd-0091]`
33. drone two launch to six zero meters  `[cmd-0050]`
34. dimmer  `[hud-0714]`
35. map two fifty  `[hud-0716]`
36. watch  `[resp-0694]`
37. drone three status  `[qry-0732]`
38. hide feed  `[hud-0704]`
39. show drone three  `[hud-0730]`
40. mark  `[resp-0696]`
41. confirm  `[resp-0690]`
42. drone one search grid nine two eight two three zero nine one  `[cmd-0015]`
43. drone two call for fire contact three  `[rej-0633]`
44. confirm
45. confirm
46. confirm
47. cancel
48. abort abort
49. all stop
50. stop, stop
51. drone two hold position
52. say again
53. dismiss
54. watch
55. mark
