import wotCore from '@node-wot/core';

const { ContentSerdes } = wotCore as any;

/**
 * Lets JSON start with a byte order mark, as some open-data servers send it.
 * The codec of node-wot alone would return such a document as one long string.
 */
export function acceptJsonWithByteOrderMark(): void {
  const serdes = ContentSerdes.get();
  const codec = serdes.codecs.get('application/json');
  serdes.addCodec({
    getMediaType: () => codec.getMediaType(),
    valueToBytes: (value: unknown, schema?: unknown, parameters?: unknown) =>
      codec.valueToBytes(value, schema, parameters),
    bytesToValue: (bytes: Buffer, schema?: unknown, parameters?: unknown) => {
      const hasMark = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
      return codec.bytesToValue(hasMark ? bytes.subarray(3) : bytes, schema, parameters);
    },
  });
}
