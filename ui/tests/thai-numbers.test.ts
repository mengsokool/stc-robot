// Run with: node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import { numbersToDigits as n } from "../src/lib/thai-numbers.ts";

test("money and counts", () => {
  assert.equal(n("ค่าเทอมสี่พันหนึ่งร้อยบาทค่ะ"), "ค่าเทอม 4,100 บาทค่ะ");
  assert.equal(n("ประมาณ สองพัน เจ็ดร้อย ถึง สี่พัน หนึ่งร้อย บาท"), "ประมาณ 2,700 ถึง 4,100 บาท");
  assert.equal(n("ยี่สิบหกหน่วยกิต"), "26 หน่วยกิต");
  assert.equal(n("สิบเอ็ดคน"), "11 คน");
  assert.equal(n("หนึ่งแสนห้าหมื่น"), "150,000");
  assert.equal(n("สองล้านห้าแสน"), "2,500,000");
  assert.equal(n("สามจุดห้า"), "3.5");
});

test("years, classes and phone numbers", () => {
  assert.equal(n("ปีการศึกษาสองพันห้าร้อยหกสิบเก้า"), "ปีการศึกษา 2569");
  assert.equal(n("ภาคเรียนที่ สอง ทับ สองพันห้าร้อยหกสิบเก้า"), "ภาคเรียนที่ 2/2569");
  assert.equal(n("ปวช. หนึ่ง ทับ หนึ่ง"), "ปวช. 1/1");
  assert.equal(n("โทร ศูนย์สี่สี่ห้าหนึ่งหนึ่งสองหนึ่งสาม"), "โทร 044511213");
});

test("words that only look like numbers stay as they are", () => {
  for (const w of ["สามารถช่วยได้ค่ะ", "ห้ามวิ่ง", "เก้าอี้", "สามี", "เสี่ยง", "ร้อยละ", "พันธุ์ไม้", "แสนดี", "สวัสดีค่ะ"]) {
    assert.equal(n(w), w);
  }
});
