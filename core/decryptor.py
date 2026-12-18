# -*- coding: utf-8 -*-
"""Reverse-engineered decryption core for Fanqie Novel's dynamic font (awesome-font).

How it works
------------
The PC reader page uses a ByteDance-built ``awesome-font`` subset font that
remaps the Unicode code points of common Chinese characters / digits / letters
into the private use area (PUA, U+E000 - U+F8FF). The page HTML contains PUA
characters and the browser renders normal glyphs through that font; scraping
the HTML directly yields garbled text, so PUA code points must be mapped back
to the real characters.

Mapping source and reliability
------------------------------
* The online font file is fixed at ``awesome-font/c/dc027189e0ba4cd.woff2``
  (a single global copy, independent of book and chapter) with 362 PUA glyphs.
* This table was built by aligning, character by character, the plaintext of
  the first 10 landing-page chapters against the obfuscated text from the PC
  reader to get ground truth (5 books, 291 conflict-free pairs), then
  cross-checking against the font glyph outlines to fill the gaps. All 362
  entries are covered, and measured PUA leftovers after decoding are 0.
* The example table in the original requirements document has a few
  misalignments (e.g. 58406 is actually 「命」, not 「到」); this table takes
  precedence.

Usage
-----
>>> from core.decryptor import decrypt_text
>>> decrypt_text("\ue423乾皇朝")   # doctest: +SKIP
'大乾皇朝'
"""

from __future__ import annotations

import re

# PUA range
PUA_START = 0xE000
PUA_END = 0xF8FF
PUA_RE = re.compile("[\ue000-\uf8ff]")

# Full font map (PUA code point -> real character), all 362 entries covered
FONT_MAP: dict[int, str] = {
    0xE3E8: 'D',  # 58344
    0xE3E9: '在',  # 58345
    0xE3EA: '主',  # 58346
    0xE3EB: '特',  # 58347
    0xE3EC: '家',  # 58348
    0xE3ED: '军',  # 58349
    0xE3EE: '然',  # 58350
    0xE3EF: '表',  # 58351
    0xE3F0: '场',  # 58352
    0xE3F1: '4',  # 58353
    0xE3F2: '要',  # 58354
    0xE3F3: '只',  # 58355
    0xE3F4: 'v',  # 58356
    0xE3F5: '和',  # 58357
    0xE3F7: '6',  # 58359
    0xE3F8: '别',  # 58360
    0xE3F9: '还',  # 58361
    0xE3FA: 'g',  # 58362
    0xE3FB: '现',  # 58363
    0xE3FC: '儿',  # 58364
    0xE3FD: '岁',  # 58365
    0xE400: '此',  # 58368
    0xE401: '象',  # 58369
    0xE402: '月',  # 58370
    0xE403: '3',  # 58371
    0xE404: '出',  # 58372
    0xE405: '战',  # 58373
    0xE406: '工',  # 58374
    0xE407: '相',  # 58375
    0xE408: 'o',  # 58376
    0xE409: '男',  # 58377
    0xE40A: '直',  # 58378
    0xE40B: '失',  # 58379
    0xE40C: '世',  # 58380
    0xE40D: 'F',  # 58381
    0xE40E: '都',  # 58382
    0xE40F: '平',  # 58383
    0xE410: '文',  # 58384
    0xE411: '什',  # 58385
    0xE412: 'V',  # 58386
    0xE413: 'O',  # 58387
    0xE414: '将',  # 58388
    0xE415: '真',  # 58389
    0xE416: 'T',  # 58390
    0xE417: '那',  # 58391
    0xE418: '当',  # 58392
    0xE41A: '会',  # 58394
    0xE41B: '立',  # 58395
    0xE41C: '些',  # 58396
    0xE41D: 'u',  # 58397
    0xE41E: '是',  # 58398
    0xE41F: '十',  # 58399
    0xE420: '张',  # 58400
    0xE421: '学',  # 58401
    0xE422: '气',  # 58402
    0xE423: '大',  # 58403
    0xE424: '爱',  # 58404
    0xE425: '两',  # 58405
    0xE426: '命',  # 58406
    0xE427: '全',  # 58407
    0xE428: '后',  # 58408
    0xE429: '东',  # 58409
    0xE42A: '性',  # 58410
    0xE42B: '通',  # 58411
    0xE42C: '被',  # 58412
    0xE42D: '1',  # 58413
    0xE42E: '它',  # 58414
    0xE42F: '乐',  # 58415
    0xE430: '接',  # 58416
    0xE431: '而',  # 58417
    0xE432: '感',  # 58418
    0xE433: '车',  # 58419
    0xE434: '山',  # 58420
    0xE435: '公',  # 58421
    0xE436: '了',  # 58422
    0xE437: '常',  # 58423
    0xE438: '以',  # 58424
    0xE439: '何',  # 58425
    0xE43A: '可',  # 58426
    0xE43B: '话',  # 58427
    0xE43C: '先',  # 58428
    0xE43D: 'p',  # 58429
    0xE43E: 'i',  # 58430
    0xE43F: '叫',  # 58431
    0xE440: '轻',  # 58432
    0xE441: 'M',  # 58433
    0xE442: '士',  # 58434
    0xE443: 'w',  # 58435
    0xE444: '着',  # 58436
    0xE445: '变',  # 58437
    0xE446: '尔',  # 58438
    0xE447: '快',  # 58439
    0xE448: 'l',  # 58440
    0xE449: '个',  # 58441
    0xE44A: '说',  # 58442
    0xE44B: '少',  # 58443
    0xE44C: '色',  # 58444
    0xE44D: '里',  # 58445
    0xE44E: '安',  # 58446
    0xE44F: '花',  # 58447
    0xE450: '远',  # 58448
    0xE451: '7',  # 58449
    0xE452: '难',  # 58450
    0xE453: '师',  # 58451
    0xE454: '放',  # 58452
    0xE455: 't',  # 58453
    0xE456: '报',  # 58454
    0xE457: '认',  # 58455
    0xE458: '面',  # 58456
    0xE459: '道',  # 58457
    0xE45A: 'S',  # 58458
    0xE45C: '克',  # 58460
    0xE45D: '地',  # 58461
    0xE45E: '度',  # 58462
    0xE45F: 'I',  # 58463
    0xE460: '好',  # 58464
    0xE461: '机',  # 58465
    0xE462: 'U',  # 58466
    0xE463: '民',  # 58467
    0xE464: '写',  # 58468
    0xE465: '把',  # 58469
    0xE466: '万',  # 58470
    0xE467: '同',  # 58471
    0xE468: '水',  # 58472
    0xE469: '新',  # 58473
    0xE46A: '没',  # 58474
    0xE46B: '书',  # 58475
    0xE46C: '电',  # 58476
    0xE46D: '吃',  # 58477
    0xE46E: '像',  # 58478
    0xE46F: '斯',  # 58479
    0xE470: '5',  # 58480
    0xE471: '为',  # 58481
    0xE472: 'y',  # 58482
    0xE473: '白',  # 58483
    0xE474: '几',  # 58484
    0xE475: '日',  # 58485
    0xE476: '教',  # 58486
    0xE477: '看',  # 58487
    0xE478: '但',  # 58488
    0xE479: '第',  # 58489
    0xE47A: '加',  # 58490
    0xE47B: '候',  # 58491
    0xE47C: '作',  # 58492
    0xE47D: '上',  # 58493
    0xE47E: '拉',  # 58494
    0xE47F: '住',  # 58495
    0xE480: '有',  # 58496
    0xE481: '法',  # 58497
    0xE482: 'r',  # 58498
    0xE483: '事',  # 58499
    0xE484: '应',  # 58500
    0xE485: '位',  # 58501
    0xE486: '利',  # 58502
    0xE487: '你',  # 58503
    0xE488: '声',  # 58504
    0xE489: '身',  # 58505
    0xE48A: '国',  # 58506
    0xE48B: '问',  # 58507
    0xE48C: '马',  # 58508
    0xE48D: '女',  # 58509
    0xE48E: '他',  # 58510
    0xE48F: 'Y',  # 58511
    0xE490: '比',  # 58512
    0xE491: '父',  # 58513
    0xE492: 'x',  # 58514
    0xE493: 'A',  # 58515
    0xE494: 'H',  # 58516
    0xE495: 'N',  # 58517
    0xE496: 's',  # 58518
    0xE497: 'X',  # 58519
    0xE498: '边',  # 58520
    0xE499: '美',  # 58521
    0xE49A: '对',  # 58522
    0xE49B: '所',  # 58523
    0xE49C: '金',  # 58524
    0xE49D: '活',  # 58525
    0xE49E: '回',  # 58526
    0xE49F: '意',  # 58527
    0xE4A0: '到',  # 58528
    0xE4A1: 'z',  # 58529
    0xE4A2: '从',  # 58530
    0xE4A3: 'j',  # 58531
    0xE4A4: '知',  # 58532
    0xE4A5: '又',  # 58533
    0xE4A6: '内',  # 58534
    0xE4A7: '因',  # 58535
    0xE4A8: '点',  # 58536
    0xE4A9: 'Q',  # 58537
    0xE4AA: '三',  # 58538
    0xE4AB: '定',  # 58539
    0xE4AC: '8',  # 58540
    0xE4AD: 'R',  # 58541
    0xE4AE: 'b',  # 58542
    0xE4AF: '正',  # 58543
    0xE4B0: '或',  # 58544
    0xE4B1: '夫',  # 58545
    0xE4B2: '向',  # 58546
    0xE4B3: '德',  # 58547
    0xE4B4: '听',  # 58548
    0xE4B5: '更',  # 58549
    0xE4B7: '得',  # 58551
    0xE4B8: '告',  # 58552
    0xE4B9: '并',  # 58553
    0xE4BA: '本',  # 58554
    0xE4BB: 'q',  # 58555
    0xE4BC: '过',  # 58556
    0xE4BD: '记',  # 58557
    0xE4BE: 'L',  # 58558
    0xE4BF: '让',  # 58559
    0xE4C0: '打',  # 58560
    0xE4C1: 'f',  # 58561
    0xE4C2: '人',  # 58562
    0xE4C3: '就',  # 58563
    0xE4C4: '者',  # 58564
    0xE4C5: '去',  # 58565
    0xE4C6: '原',  # 58566
    0xE4C7: '满',  # 58567
    0xE4C8: '体',  # 58568
    0xE4C9: '做',  # 58569
    0xE4CA: '经',  # 58570
    0xE4CB: 'K',  # 58571
    0xE4CC: '走',  # 58572
    0xE4CD: '如',  # 58573
    0xE4CE: '孩',  # 58574
    0xE4CF: 'c',  # 58575
    0xE4D0: 'G',  # 58576
    0xE4D1: '给',  # 58577
    0xE4D2: '使',  # 58578
    0xE4D3: '物',  # 58579
    0xE4D5: '最',  # 58581
    0xE4D6: '笑',  # 58582
    0xE4D7: '部',  # 58583
    0xE4D9: '员',  # 58585
    0xE4DA: '等',  # 58586
    0xE4DB: '受',  # 58587
    0xE4DC: 'k',  # 58588
    0xE4DD: '行',  # 58589
    0xE4DE: '一',  # 58590
    0xE4DF: '条',  # 58591
    0xE4E0: '果',  # 58592
    0xE4E1: '动',  # 58593
    0xE4E2: '光',  # 58594
    0xE4E3: '门',  # 58595
    0xE4E4: '头',  # 58596
    0xE4E5: '见',  # 58597
    0xE4E6: '往',  # 58598
    0xE4E7: '自',  # 58599
    0xE4E8: '解',  # 58600
    0xE4E9: '成',  # 58601
    0xE4EA: '处',  # 58602
    0xE4EB: '天',  # 58603
    0xE4EC: '能',  # 58604
    0xE4ED: '于',  # 58605
    0xE4EE: '名',  # 58606
    0xE4EF: '其',  # 58607
    0xE4F0: '发',  # 58608
    0xE4F1: '总',  # 58609
    0xE4F2: '母',  # 58610
    0xE4F3: '的',  # 58611
    0xE4F4: '死',  # 58612
    0xE4F5: '手',  # 58613
    0xE4F6: '入',  # 58614
    0xE4F7: '路',  # 58615
    0xE4F8: '进',  # 58616
    0xE4F9: '心',  # 58617
    0xE4FA: '来',  # 58618
    0xE4FB: 'h',  # 58619
    0xE4FC: '时',  # 58620
    0xE4FD: '力',  # 58621
    0xE4FE: '多',  # 58622
    0xE4FF: '开',  # 58623
    0xE500: '已',  # 58624
    0xE501: '许',  # 58625
    0xE502: 'd',  # 58626
    0xE503: '至',  # 58627
    0xE504: '由',  # 58628
    0xE505: '很',  # 58629
    0xE506: '界',  # 58630
    0xE507: 'n',  # 58631
    0xE508: '小',  # 58632
    0xE509: '与',  # 58633
    0xE50A: 'Z',  # 58634
    0xE50B: '想',  # 58635
    0xE50C: '代',  # 58636
    0xE50D: '么',  # 58637
    0xE50E: '分',  # 58638
    0xE50F: '生',  # 58639
    0xE510: '口',  # 58640
    0xE511: '再',  # 58641
    0xE512: '妈',  # 58642
    0xE513: '望',  # 58643
    0xE514: '次',  # 58644
    0xE515: '西',  # 58645
    0xE516: '风',  # 58646
    0xE517: '种',  # 58647
    0xE518: '带',  # 58648
    0xE519: 'J',  # 58649
    0xE51B: '实',  # 58651
    0xE51C: '情',  # 58652
    0xE51D: '才',  # 58653
    0xE51E: '这',  # 58654
    0xE520: 'E',  # 58656
    0xE521: '我',  # 58657
    0xE522: '神',  # 58658
    0xE523: '格',  # 58659
    0xE524: '长',  # 58660
    0xE525: '觉',  # 58661
    0xE526: '间',  # 58662
    0xE527: '年',  # 58663
    0xE528: '眼',  # 58664
    0xE529: '无',  # 58665
    0xE52A: '不',  # 58666
    0xE52B: '亲',  # 58667
    0xE52C: '关',  # 58668
    0xE52D: '结',  # 58669
    0xE52E: '0',  # 58670
    0xE52F: '友',  # 58671
    0xE530: '信',  # 58672
    0xE531: '下',  # 58673
    0xE532: '却',  # 58674
    0xE533: '重',  # 58675
    0xE534: '己',  # 58676
    0xE535: '老',  # 58677
    0xE536: '2',  # 58678
    0xE537: '音',  # 58679
    0xE538: '字',  # 58680
    0xE539: 'm',  # 58681
    0xE53A: '呢',  # 58682
    0xE53B: '明',  # 58683
    0xE53C: '之',  # 58684
    0xE53D: '前',  # 58685
    0xE53E: '高',  # 58686
    0xE53F: 'P',  # 58687
    0xE540: 'B',  # 58688
    0xE541: '目',  # 58689
    0xE542: '太',  # 58690
    0xE543: 'e',  # 58691
    0xE544: '9',  # 58692
    0xE545: '起',  # 58693
    0xE546: '稜',  # 58694
    0xE547: '她',  # 58695
    0xE548: '也',  # 58696
    0xE549: 'W',  # 58697
    0xE54A: '用',  # 58698
    0xE54B: '方',  # 58699
    0xE54C: '子',  # 58700
    0xE54D: '英',  # 58701
    0xE54E: '每',  # 58702
    0xE54F: '理',  # 58703
    0xE550: '便',  # 58704
    0xE551: '四',  # 58705
    0xE552: '数',  # 58706
    0xE553: '期',  # 58707
    0xE554: '中',  # 58708
    0xE555: 'C',  # 58709
    0xE556: '外',  # 58710
    0xE557: '样',  # 58711
    0xE558: 'a',  # 58712
    0xE559: '海',  # 58713
    0xE55A: '们',  # 58714
    0xE55B: '任',  # 58715
}

# Compatible with the "decimal string key" form from the requirements document, so external scripts can reuse it directly
FONT_MAP_DECIMAL: dict[str, str] = {str(k): v for k, v in FONT_MAP.items()}


def is_pua(char: str) -> bool:
    """Return whether a single character falls in the Unicode private use area."""
    return len(char) == 1 and PUA_START <= ord(char) <= PUA_END


def decrypt_text(text: str) -> str:
    """Restore text containing PUA-obfuscated characters to readable plaintext.

    Characters without a mapping (normal Chinese, punctuation, newlines, etc.)
    are kept as is, which makes this idempotent: calling it again on already
    decrypted text has no side effects.
    """
    if not text:
        return ""
    if not PUA_RE.search(text):
        return text
    return "".join(FONT_MAP.get(ord(ch), ch) for ch in text)


def has_obfuscation(text: str) -> bool:
    """Return whether the text still contains PUA-obfuscated characters."""
    return bool(text) and bool(PUA_RE.search(text))


def remaining_pua(text: str) -> list[str]:
    """Return the PUA characters in the text that are still unmapped (deduplicated, in order of appearance)."""
    seen: list[str] = []
    for ch in text:
        if is_pua(ch) and ch not in seen:
            seen.append(ch)
    return seen


def register_font_map(mapping: dict[int, str]) -> None:
    """Register / override extra font mappings.

    When Fanqie updates the ``awesome-font`` version (the font file name hash
    changes), you can fetch the new font at runtime, compare it, and register
    the incremental mappings here without changing code.
    """
    for codepoint, char in mapping.items():
        if PUA_START <= int(codepoint) <= PUA_END:
            FONT_MAP[int(codepoint)] = char
    FONT_MAP_DECIMAL.clear()
    FONT_MAP_DECIMAL.update({str(k): v for k, v in FONT_MAP.items()})


if __name__ == "__main__":
    import sys

    sample = sys.argv[1] if len(sys.argv) > 1 else (
        "\ue423乾皇朝，疆域亿\ue466\ue44d。北\ue45d，黑潭\ue434，七\ue402初九。"
    )
    plain = decrypt_text(sample)
    print(plain)
    leftover = remaining_pua(plain)
    if leftover:
        print("Unmapped PUA characters remain:", leftover)
        raise SystemExit(1)
    print("\n[OK] Decryption complete, no PUA left")
