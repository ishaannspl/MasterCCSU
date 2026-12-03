# VC and photo check (one picture per clipping)

You get one picture per newspaper clipping that will go into today's CCSU collage, numbered in the order of the list at the end (#1 first). Look at every picture itself. Do not read other files.

For EVERY clipping answer two questions:

1. `vc`: does the clipping name the CCSU Vice-Chancellor? Look at the headline, the text and any photo caption for कुलपति, कुलपति प्रो. संगीता शुक्ला, संगीता शुक्ला, Sangeeta Shukla, Vice-Chancellor, VC. true or false. Many Hindustan clippings have no machine-read text, so read the picture carefully.
2. `photo`: does the clipping contain a real photograph (people, an event, a building)? Tables, logos, boxed notices, charts, drawings and plain text = false.

The owner's most important rule: every VC story is shown big at the top. Missing a VC story is worse than a false alarm, so when the VC is named anywhere in the clipping, say true.

Write the file named at the end (OUTPUT FILE) as JSON with an entry for EVERY id in the list, full id as the key, then stop:

```json
{"<full id>": {"vc": true, "photo": true}, "<full id>": {"vc": false, "photo": false}}
```
